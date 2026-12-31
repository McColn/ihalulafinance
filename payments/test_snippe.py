"""Sending the money of a request with Snippe. A pretend Snippe answers; nothing leaves this computer."""
import hashlib
import hmac
import io
import json
import time
import urllib.error
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from budgets import services as budget
from budgets.models import BudgetLine, BudgetPeriod
from core import sms
from core.models import Notification
from finance.models import Expense

from . import payouts, snippe
from .models import PaymentRequest, Payout
from .tests import FlowBase

ON = dict(SNIPPE_ENABLED=True, SNIPPE_API_KEY="snp_test_secret", SNIPPE_WEBHOOK_SECRET="whsec_test", PRODUCTION=False,
          SNIPPE_WEBHOOK_URL="https://hr.example.com/webhooks/snippe/", SNIPPE_BASE_URL="https://snippe.invalid",
          SMS_BACKEND="locmem")


class FakeSnippe:
    """Answers like the documentation says. `sends` queues what happens to the next payouts."""

    def __init__(self):
        self.calls, self.records, self.sends = [], {}, []

    def open(self, request, timeout=None):
        path = request.full_url.split("snippe.invalid", 1)[1]
        body = json.loads(request.data) if request.data else None
        self.calls.append((request.get_method(), path, body, request.get_header("Idempotency-key"), request.get_header("Authorization")))
        if path == "/v1/payouts/send":
            how = self.sends.pop(0) if self.sends else "ok"
            if how == "lost before":
                raise TimeoutError
            if isinstance(how, tuple):
                raise self.error(request, *how)
            key = request.get_header("Idempotency-key")
            if key not in self.records:
                self.records[key] = {
                    "reference": f"ref-{len(self.records) + 1}", "status": "pending", "metadata": body["metadata"],
                    "amount": {"value": body["amount"], "currency": "TZS"}, "fees": {"value": 1500, "currency": "TZS"},
                    "created_at": timezone.now().isoformat()}
            if how == "lost after":
                raise TimeoutError
            return self.answer(self.records[key])
        if path.startswith("/v1/payouts/fee"):
            return self.answer({"fee_amount": 1500})
        if path.startswith("/v1/payouts?"):
            items = list(self.records.values())[::-1]
            return self.answer({"items": items, "total": len(items)})
        found = [r for r in self.records.values() if path == f"/v1/payouts/{r['reference']}"]
        if not found:
            raise self.error(request, 404, "not_found", "payout not found")
        return self.answer(found[0])

    @staticmethod
    def answer(data):
        return io.BytesIO(json.dumps({"status": "success", "code": 200, "data": data}).encode())

    @staticmethod
    def error(request, status, code, message):
        body = io.BytesIO(json.dumps({"status": "error", "code": status, "error_code": code, "message": message}).encode())
        return urllib.error.HTTPError(request.full_url, status, message, {}, body)

    def sent(self):
        return [c for c in self.calls if c[1] == "/v1/payouts/send"]


@override_settings(**ON)
class SnippePaymentTests(FlowBase):
    def setUp(self):
        super().setUp()
        self.api = FakeSnippe()
        patch = mock.patch.object(snippe, "_opener", self.api)
        patch.start()
        self.addCleanup(patch.stop)

    # ---- helpers
    def ready(self, **extra):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        data = {"method": "bank", "institution": "CRDB Bank", "account_name": "Sara T", "account_number": "0150 22-33", "via_snippe": "on"}
        self.prepared = self.act(self.accountant, req, "prepare", **{**data, **extra})
        req.refresh_from_db()
        return req

    def pay(self, req):
        """Type the code. `act` would ask for a new one by itself."""
        r = self.act(self.accountant, req, "release")
        req.refresh_from_db()
        return r

    def hook(self, payout, status, kind=None, secret="whsec_test", age=0, live=False, **data):
        body = json.dumps({"id": "evt_1", "type": kind or f"payout.{status}", "livemode": live, "data": {
            "reference": payout.reference or "ref-1", "status": status, "amount": {"value": int(payout.amount), "currency": "TZS"},
            "settlement": {"fees": {"value": 1500, "currency": "TZS"}}, "metadata": {"payout_key": payout.key}, **data}}).encode()
        stamp = str(int(time.time()) - age)
        signature = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        self.client.logout()
        return self.client.post("/webhooks/snippe/", body, content_type="application/json",
                                headers={"X-Webhook-Timestamp": stamp, "X-Webhook-Signature": signature})

    # ---- the normal way
    def test_the_code_sends_the_money_and_it_is_paid_when_it_arrives(self):
        req = self.ready(receipt_required="on")
        self.assertTrue(req.via_snippe)
        self.assertEqual(self.api.sent(), [])  # nothing before the code
        self.pay(req)
        payout = req.payouts.get()
        self.assertEqual((req.status, payout.status, payout.reference, payout.fee), ("sending", "pending", "ref-1", 1500))
        method, path, body, key, auth = self.api.sent()[0]
        self.assertEqual({k: body[k] for k in ("amount", "channel", "recipient_bank", "recipient_account", "recipient_name", "webhook_url")},
                         {"amount": 250000, "channel": "bank", "recipient_bank": "CRDB", "recipient_account": "01502233",
                          "recipient_name": "Sara T", "webhook_url": ON["SNIPPE_WEBHOOK_URL"]})
        self.assertNotIn(req.title, json.dumps(body))
        self.assertEqual((key, auth), (payout.key, "Bearer snp_test_secret"))
        self.assertLessEqual(len(key), 30)
        self.assertFalse(Expense.objects.exists())

        self.assertEqual(self.hook(payout, "completed", external_reference="BANK9").status_code, 200)
        req.refresh_from_db()
        payout.refresh_from_db()
        self.assertEqual((req.status, req.paid_by, payout.status, payout.external_reference), ("paid", self.accountant, "completed", "BANK9"))
        self.assertEqual(sorted(Expense.objects.values_list("amount", flat=True)), [Decimal(1500), Decimal(250000)])
        self.assertTrue(all(e.title.startswith("[TEST]") for e in Expense.objects.all()))  # sandbox
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains="was paid").exists())
        # The same message again changes nothing.
        self.hook(payout, "completed")
        self.assertEqual((Expense.objects.count(), req.steps.filter(action="paid").count()), (2, 1))
        self.as_(self.director)
        page = self.client.get(req.get_absolute_url())
        self.assertEqual([s["role"] for s in page.context["stages"]], ["Requested", "Recommended", "Approved", "Paid"])
        self.assertContains(page, "Sandbox test")
        self.assertNotContains(page, "snp_test_secret")

    def test_mobile_money(self):
        req = self.ready(method="mobile", institution="Airtel Money", account_number="0784 000 111")
        self.pay(req)
        body = self.api.sent()[0][2]
        self.assertEqual((body["channel"], body["recipient_phone"]), ("mobile", "255784000111"))

    def test_the_fee_is_told_with_the_code(self):
        self.ready()
        text = " ".join(str(m) for m in self.client.get(reverse("request_list")).context["messages"])
        self.assertIn("251,500", text)

    def test_while_sending_nothing_can_be_done_to_it(self):
        req = self.ready()
        self.pay(req)
        for user in (self.accountant, self.staff):
            for action, data in {"cancel": {"reason": "x"}, "release": {"code": "123456"},
                                 "prepare": {"method": "cash", "account_name": "Z"}}.items():
                self.act(user, req, action, **data)
        req.refresh_from_db()
        self.assertEqual((req.status, req.payment_method, len(self.api.sent())), ("sending", "bank", 1))
        self.as_(self.accountant)
        page = self.client.get(req.get_absolute_url())
        self.assertContains(page, "data-payout-watch")
        self.assertFalse(page.context["can_cancel"] or page.context["can_prepare"] or page.context["can_release"])
        self.assertContains(self.client.get(reverse("payment_queue")), "Being sent with Snippe")
        self.as_(self.staff)
        self.assertNotContains(self.client.get(req.get_absolute_url()), "data-payout-watch")
        self.assertEqual(self.client.get(reverse("request_payout", args=[req.pk])).status_code, 404)

    def test_the_budget_stays_reserved_while_sending(self):
        req = self.ready()
        today = timezone.localdate()
        period = BudgetPeriod.objects.create(name="P", start_date=today - timedelta(days=1), end_date=today + timedelta(days=9))
        line = BudgetLine.objects.create(period=period, department=self.ops, name="Supplies", planned=1000000)
        PaymentRequest.objects.filter(pk=req.pk).update(budget_line=line)
        req.refresh_from_db()
        self.pay(req)
        self.assertEqual((req.status, budget.line_with_figures(line.pk).available), ("sending", Decimal(750000)))

    # ---- refused or failed
    def test_a_refusal_gives_it_back_to_the_accountant(self):
        self.api.sends = [(500, "payment_failed", "insufficient balance: available 5000, required 6500")]
        req = self.ready()
        self.pay(req)
        self.assertEqual((req.status, req.payouts.get().status), ("ready", "failed"))
        self.assertIn("not enough money", req.steps.last().note)
        self.assertFalse(Expense.objects.exists())
        self.pay(req)  # with a new code, as a new payout with a new key
        keys = [c[3] for c in self.api.sent()]
        self.assertEqual((req.status, len(set(keys))), ("sending", 2))

    def test_a_failed_payout_can_be_corrected_and_paid(self):
        req = self.ready()
        self.pay(req)
        self.hook(req.payouts.get(), "failed", failure_reason="Invalid recipient number.")
        req.refresh_from_db()
        self.assertEqual((req.status, Expense.objects.count()), ("ready", 0))
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains="Invalid recipient number.").exists())
        self.act(self.accountant, req, "prepare", method="cash", account_name="Sara T")
        self.act(self.accountant, req, "release")
        req.refresh_from_db()
        self.assertEqual((req.status, len(self.api.sent()), Expense.objects.count()), ("paid", 1, 1))
        # Snippe changes its mind: told, not recorded twice.
        self.hook(req.payouts.get(), "completed")
        self.assertEqual(Expense.objects.count(), 1)
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains="paid twice").exists())

    def test_money_sent_back_after_arriving(self):
        req = self.ready()
        self.pay(req)
        payout = req.payouts.get()
        self.hook(payout, "completed")
        self.hook(payout, "reversed")
        req.refresh_from_db()
        self.assertEqual((req.status, req.paid_on, req.payouts.get().status), ("ready", None, "reversed"))
        self.assertEqual([e.amount for e in Expense.objects.all()], [Decimal(1500)])  # the fee was still charged

    # ---- no answer: never pay twice
    def test_no_answer_but_snippe_had_it(self):
        self.api.sends = ["lost after"]
        req = self.ready()
        self.pay(req)
        payout = req.payouts.get()
        self.assertEqual((req.status, payout.status, payout.reference), ("sending", "unknown", ""))
        payouts.check(payout, resend=True)
        self.assertEqual((payout.status, payout.reference, len(self.api.sent())), ("pending", "ref-1", 1))

    def test_no_answer_and_snippe_never_had_it(self):
        self.api.sends = ["lost before"]
        req = self.ready()
        self.pay(req)
        payout = req.payouts.get()
        payouts.check(payout)  # only looks
        self.assertEqual((payout.status, len(self.api.sent())), ("unknown", 1))
        Payout.objects.update(checked_at=None)
        self.as_(self.accountant)
        self.client.post(reverse("request_payout", args=[req.pk]))  # "Check now"
        first, second = self.api.sent()
        self.assertEqual((first[2], first[3]), (second[2], second[3]))  # same words, same key
        payout.refresh_from_db()
        self.assertEqual(payout.status, "pending")

    def test_a_refused_repeat_proves_nothing(self):
        self.api.sends = ["lost before", (401, "AUTH_007", "invalid API key")]
        req = self.ready()
        self.pay(req)
        payouts.check(req.payouts.get(), resend=True)
        req.refresh_from_db()
        self.assertEqual((req.status, req.payouts.get().status), ("sending", "unknown"))

    def test_after_a_day_it_is_never_repeated(self):
        self.api.sends = ["lost before"]
        req = self.ready()
        self.pay(req)
        Payout.objects.update(created_at=timezone.now() - timedelta(hours=25))
        payouts.check(req.payouts.get(), resend=True)
        req.refresh_from_db()
        self.assertEqual((req.status, req.payouts.get().status, len(self.api.sent())), ("ready", "failed", 1))

    def test_a_server_error_is_not_a_no(self):
        self.api.sends = [(500, "PAY_001", "failed to initiate payment")]
        req = self.ready()
        self.pay(req)
        self.assertEqual((req.status, req.payouts.get().status), ("sending", "unknown"))

    def test_the_page_and_the_command_find_out_without_a_webhook(self):
        from django.core.management import call_command
        req = self.ready()
        self.pay(req)
        self.api.records[req.payouts.get().key]["status"] = "completed"
        Payout.objects.update(checked_at=None)
        self.as_(self.accountant)
        self.assertEqual(self.client.get(reverse("request_payout", args=[req.pk])).json(), {"status": "paid"})
        call_command("check_payouts", stdout=io.StringIO())
        self.assertEqual(Expense.objects.count(), 2)

    def test_two_payments_at_once_send_one(self):
        from . import services as flow
        req = self.ready()
        checked = flow.fingerprint(req)
        payouts.send(req, self.accountant, checked)
        with self.assertRaises(flow.NotAllowed):
            payouts.send(req, self.payer2, checked)
        self.assertEqual(len(self.api.sent()), 1)

    # ---- messages that are not from Snippe, or not about this
    def test_forged_and_mismatched_messages(self):
        req = self.ready()
        self.pay(req)
        payout = req.payouts.get()
        self.assertEqual(self.hook(payout, "completed", secret="wrong").status_code, 400)
        self.assertEqual(self.hook(payout, "completed", age=600).status_code, 400)
        with override_settings(SNIPPE_WEBHOOK_SECRET=""):
            self.assertEqual(self.hook(payout, "completed", secret="").status_code, 400)
        self.assertEqual(self.client.get("/webhooks/snippe/").status_code, 405)
        self.hook(payout, "completed", live=True)
        self.hook(payout, "completed", kind="payment.completed")
        self.hook(payout, "completed", reference="other", metadata={})
        self.hook(payout, "completed", amount={"value": 1, "currency": "TZS"})
        req.refresh_from_db()
        self.assertEqual((req.status, Expense.objects.count()), ("sending", 0))

    # ---- before the code is used
    def test_accounts_snippe_cannot_pay_are_refused_on_the_form(self):
        req = self.ready(institution="Some Village Bank")
        self.assertEqual((req.status, set(self.prepared.context["prepare_form"].errors)), ("approved", {"institution"}))
        for data, field in [({"method": "mobile", "institution": "T-Pesa", "account_number": "0732 000 111"}, "institution"),
                            ({"method": "mobile", "institution": "M-Pesa", "account_number": "+44 7700 900123"}, "account_number"),
                            ({"method": "bank", "institution": "NMB", "account_number": "??"}, "account_number")]:
            r = self.act(self.accountant, req, "prepare", account_name="S", via_snippe="on", **data)
            self.assertEqual(set(r.context["prepare_form"].errors), {field}, data)
        PaymentRequest.objects.filter(pk=req.pk).update(amount=4999)
        good = {"method": "bank", "institution": "NMB Bank", "account_name": "S", "account_number": "1234567"}
        r = self.act(self.accountant, req, "prepare", via_snippe="on", **good)
        self.assertEqual(set(r.context["prepare_form"].errors), {"via_snippe"})
        self.act(self.accountant, req, "prepare", **good)  # by hand: any amount
        req.refresh_from_db()
        self.assertEqual((req.status, req.via_snippe), ("ready", False))

    def test_other_methods_and_unticked_are_paid_by_hand(self):
        req = self.ready(method="lipa", institution="M-Pesa", account_number="556677")
        self.assertFalse(req.via_snippe)
        self.pay(req)
        self.assertEqual((req.status, self.api.sent()), ("paid", []))

    def test_wrong_settings_stop_before_the_code_is_used(self):
        req = self.ready()
        code = sms.outbox[-1]["text"][:6]
        for change in ({"SNIPPE_ENABLED": False}, {"SNIPPE_API_KEY": ""}, {"SNIPPE_API_KEY": "snp_live"}, {"PRODUCTION": True}):
            with override_settings(**change):
                self.act(self.accountant, req, "release", code=code)
            req.refresh_from_db()
            self.assertEqual((req.status, self.api.sent()), ("ready", []), change)
        self.act(self.accountant, req, "release", code=code)  # still good
        req.refresh_from_db()
        self.assertEqual(req.status, "sending")

    def test_switched_off_there_is_no_choice(self):
        with override_settings(SNIPPE_ENABLED=False):
            req = self.ready()
            self.assertFalse(req.via_snippe)
            self.assertNotContains(self.client.get(req.get_absolute_url()), "via_snippe")


class BankNameTests(SimpleTestCase):
    def test_names_in_the_system_are_known(self):
        from employees.models import BANKS
        self.assertEqual([b for b in BANKS if not snippe.bank_code(b)], [])
        for name, code in {"CRDB BANK PLC": "CRDB", "nmb": "NMB", "National Bank of Commerce Ltd": "NBC", "I&M Bank": "IMBANK",
                           "Stanbic Bank Tanzania": "STANBIC", "GT Bank": "GT BANK", "Standard Chartered Bank (T) Ltd": "SCB",
                           "Bank of Africa": "BOA", "People's Bank of Zanzibar": "PBZ"}.items():
            self.assertEqual(snippe.bank_code(name), code, name)
        for name in ("", "Bank", "CRD", "NMB or CRDB", "Tanzania", "My Bank"):
            self.assertEqual(snippe.bank_code(name), "", name)
