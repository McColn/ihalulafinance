"""Sending payroll payments with Snippe. A pretend Snippe answers; nothing leaves this computer."""
import io
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import ApprovalToken, Notification
from finance.models import Expense
from payments import payouts, snippe
from payments.models import Payout
from payments import test_snippe as requests
from payments.test_snippe import ON, FakeSnippe

from . import disbursement, tests as base
from .models import PaymentLine, Payroll, PayrollPayment
from .tests import line_data

REFUSED = (400, "validation_error", "invalid account")
BUSY = (429, "rate_limited", "slow down")


@override_settings(**ON)
class PayrollSnippeTests(TestCase):
    payment = base.DisbursementTests.payment
    code = base.DisbursementTests.code
    hook = requests.SnippePaymentTests.hook

    def setUp(self):
        base.DisbursementTests.setUp(self)
        self.api = FakeSnippe()
        patch = mock.patch.object(snippe, "_opener", self.api)
        patch.start()
        self.addCleanup(patch.stop)
        self.net = self.payment("net")
        self.net.lines.filter(name="Neema Nyoni").update(method="mobile", institution="M-Pesa", account_number="+255765444555")

    # ---- helpers
    def initiate(self, payment=None, **data):
        payment = payment or self.net
        self.client.force_login(self.accountant)
        return self.client.post(payment.get_absolute_url(), {**line_data(payment), "action": "pay", "via_snippe": "on", **data}, follow=True)

    def release(self, *payments):
        ids = [p.pk for p in payments or [self.net]]
        self.client.force_login(self.director)
        self.client.post(reverse("payment_token"), {"ids": ids})
        token = ApprovalToken.objects.filter(user=self.director).latest("pk")
        self.confirm = self.client.get(reverse("payment_confirm", args=[token.pk]), {"ids": ids})
        r = self.client.post(reverse("payment_confirm", args=[token.pk]), {"ids": ids, "code": self.code()})
        self.net.refresh_from_db()
        return r

    def line(self, name):
        return self.net.lines.get(name__startswith=name)

    def end(self, name, status="completed", **data):
        self.hook(self.line(name).payout, status, **data)
        self.net.refresh_from_db()

    def poll(self, **post):
        self.client.force_login(self.director)
        url = reverse("payroll_payment_sending", args=[self.net.pk])
        r = self.client.post(url, post) if post else self.client.get(url)
        self.net.refresh_from_db()
        return r

    def later(self, **age):
        """Let time pass since Snippe was last asked."""
        for field in ("checked_at", "created_at"):
            for p in Payout.objects.exclude(**{field: None}):
                Payout.objects.filter(pk=p.pk).update(**{field: getattr(p, field) - timedelta(**age)})

    def salaries(self):
        return sum(e.amount for e in Expense.objects.filter(category="salaries"))

    # ---- the normal way
    def test_each_employee_is_sent_their_salary_and_it_is_paid_when_it_arrives(self):
        self.assertContains(self.client_page(), "Send the money with Snippe")
        self.initiate()
        self.assertEqual(self.api.sent(), [])  # nothing before the director's code
        r = self.release()
        self.assertRedirects(r, self.net.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual(self.net.status, "sending")
        self.assertFalse(Expense.objects.exists())
        sent = {c[2]["recipient_name"]: c[2] for c in self.api.sent()}
        self.assertEqual(len(sent), 3)
        wema = self.line("Wema")
        self.assertEqual((sent["WEMA KWEKA"]["recipient_bank"], sent["WEMA KWEKA"]["recipient_account"]), ("CRDB", "015200001111"))
        self.assertEqual(sent["WEMA KWEKA"]["amount"], int(wema.amount.quantize(Decimal(1), rounding="ROUND_HALF_UP")))
        self.assertEqual(sent["Juma Ali"]["recipient_phone"], "255784000333")
        self.assertContains(self.client.get(self.net.get_absolute_url()), "Snippe is sending the money")

        self.end("Wema")
        self.end("Wema")  # Snippe repeats itself: nothing is counted twice
        self.assertEqual((self.net.status, self.net.paid_amount, self.salaries()), ("sending", wema.amount, wema.amount))
        self.assertEqual(Notification.objects.filter(recipient=self.wema, text__contains="salary of").count(), 1)
        self.assertFalse(Notification.objects.filter(recipient=self.juma, text__contains="salary of").exists())
        self.end("Juma")
        self.end("Neema")
        self.assertEqual((self.net.status, self.net.due, self.salaries()), ("paid", 0, self.payroll.total_net))
        fees = Expense.objects.get(payee="Snippe")
        self.assertEqual((fees.amount, fees.payroll), (4500, self.payroll))
        self.assertTrue(all(e.title.startswith("[TEST] ") for e in Expense.objects.all()))
        self.client.force_login(self.clerk)
        page = self.client.get(self.payroll.get_absolute_url())
        self.assertEqual(page.context["recorded_total"], self.payroll.total_net)  # the fees are not payroll cost
        self.assertTrue(next(e for e in page.context["expenses"] if e.key == "net").recorded)

    def client_page(self):
        self.client.force_login(self.accountant)
        return self.client.get(self.net.get_absolute_url())

    # ---- some fail
    def test_only_the_failed_receiver_is_corrected_and_paid_again(self):
        self.initiate()
        self.api.sends = ["ok", REFUSED, "ok"]
        self.release()
        failed = self.net.lines.get(payouts__status="failed")
        others = list(self.net.lines.exclude(pk=failed.pk))
        self.assertEqual(self.net.status, "sending")
        for line in others:
            self.hook(line.payout, "completed")
        self.net.refresh_from_db()
        self.assertEqual((self.net.status, self.net.due, self.net.initiated_by), ("waiting", failed.amount, None))
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains=failed.name).exists())
        page = self.client_page()
        self.assertContains(page, "invalid account")
        self.assertEqual([f.instance.pk for f in page.context["formset"].forms], [failed.pk])  # the paid ones are locked
        # A forged change of a paid receiver, or a reset, does not touch them.
        paid = others[0]
        self.client.post(self.net.get_absolute_url(), {**line_data(self.net, {paid.pk: {"account_number": "999"}}), "action": "save"})
        self.client.post(self.net.get_absolute_url(), {"action": "reset"})
        fresh = PaymentLine.objects.get(pk=paid.pk)
        self.assertEqual((fresh.account_number, fresh.state), (paid.account_number, "paid"))
        PaymentLine.objects.filter(pk=failed.pk).update(method="bank", institution="NMB Bank", account_number="222333444")
        self.again(failed)
        self.assertEqual(len(self.api.sent()), 4)
        self.assertEqual(self.api.sent()[-1][2]["recipient_account"], "222333444")
        self.hook(PaymentLine.objects.get(pk=failed.pk).payout, "completed")
        self.net.refresh_from_db()
        self.assertEqual((self.net.status, self.salaries()), ("paid", self.payroll.total_net))
        # A payroll whose money moved cannot be deleted.
        self.assertTrue(disbursement.has_started(self.payroll))

    def again(self, line, **data):
        self.client.force_login(self.accountant)
        form = {"lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1", "lines-0-id": str(line.pk), "action": "pay", "via_snippe": "on"}
        line.refresh_from_db()
        form.update({f"lines-0-{n}": getattr(line, n) for n in ("method", "institution", "account_name", "account_number", "reference")})
        form.update(data)
        self.client.post(self.net.get_absolute_url(), {k: v for k, v in form.items() if v is not None})
        self.net.refresh_from_db()
        self.assertEqual(self.net.status, "pending")
        self.release()

    def test_failed_payroll_cannot_be_deleted(self):
        self.initiate()
        self.api.sends = [REFUSED] * 3
        r = self.release()
        self.assertEqual((self.net.status, Expense.objects.count()), ("waiting", 0))
        self.assertRedirects(r, self.net.get_absolute_url(), fetch_redirect_response=False)
        self.client.force_login(self.make_admin())
        self.client.post(reverse("payroll_delete", args=[self.payroll.pk]))
        self.assertTrue(Payroll.objects.filter(pk=self.payroll.pk).exists())

    def make_admin(self):
        from employees.models import Employee
        return Employee.objects.create_superuser("root@corp.test", "x", first_name="Root", last_name="Admin")

    def test_a_late_arrival_while_paying_again_is_not_lost_and_is_reported(self):
        self.initiate()
        self.release()
        self.end("Wema"), self.end("Juma")
        first = self.line("Neema").payout
        self.end("Neema", "failed", failure_reason="Wrong number")
        self.assertEqual(self.net.status, "waiting")
        self.again(self.line("Neema"))
        second = self.line("Neema").payout
        self.assertNotEqual(first.pk, second.pk)
        self.hook(first, "completed")  # it did arrive after all
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains="paid twice").exists())
        self.hook(second, "failed")
        self.net.refresh_from_db()
        self.assertEqual((self.net.status, self.salaries()), ("paid", self.payroll.total_net))

    def test_a_late_arrival_before_paying_again_leaves_nobody_to_pay(self):
        self.initiate()
        self.release()
        self.end("Wema"), self.end("Juma")
        self.end("Neema", "failed")
        self.end("Neema", "completed")
        self.assertEqual((self.net.status, self.net.due), ("paid", 0))

    def test_money_sent_back_makes_only_that_receiver_unpaid(self):
        self.initiate()
        self.release()
        for name in ("Wema", "Juma", "Neema"):
            self.end(name)
        juma = self.line("Juma")
        self.end("Juma", "reversed")
        self.assertEqual((self.net.status, self.net.due), ("waiting", juma.amount))
        self.assertEqual(self.salaries(), self.payroll.total_net - juma.amount)
        self.assertEqual(Expense.objects.get(payee="Snippe").amount, 4500)  # the fee was still charged

    # ---- by hand
    def test_receivers_snippe_cannot_pay_are_paid_by_hand(self):
        self.net.lines.filter(name="Neema Nyoni").update(institution="T-Pesa")
        self.assertContains(self.client_page(), "Snippe does not send to T-Pesa")
        self.assertContains(self.initiate(), "Snippe cannot pay 1 of the receivers")
        self.release()
        self.assertContains(self.confirm, "Paid by hand, not by Snippe")
        self.assertEqual((len(self.api.sent()), self.net.status, self.line("Neema").state), (2, "sending", "paid"))
        self.assertEqual(self.salaries(), self.line("Neema").amount)
        self.end("Wema"), self.end("Juma")
        self.assertEqual((self.net.status, self.salaries()), ("paid", self.payroll.total_net))

    def test_without_the_tick_nothing_is_sent(self):
        self.client.force_login(self.accountant)
        self.client.post(self.net.get_absolute_url(), {**line_data(self.net), "action": "pay"})
        self.release()
        self.assertEqual((self.api.calls, self.net.status, self.salaries()), ([], "paid", self.payroll.total_net))
        self.assertEqual(self.net.lines.filter(state="paid").count(), 3)

    def test_an_institution_is_paid_too_with_both_shares_recorded(self):
        nssf = self.payment("nssf")
        nssf.lines.update(method="bank", institution="NMB Bank", account_number="1234567", reference="M-77")
        self.assertFalse(self.client_get(nssf).context["snippe_default"])
        self.initiate(nssf)
        self.release(nssf)
        self.assertIn("ref M-77", self.api.sent()[0][2]["narration"])
        self.assertFalse(Expense.objects.exists())
        self.hook(Payout.objects.get(), "completed")
        self.assertEqual(sum(e.amount for e in Expense.objects.filter(category="nssf")), nssf.amount)
        self.assertEqual(Expense.objects.filter(category="nssf").count(), 2)

    def client_get(self, payment):
        self.client.force_login(self.accountant)
        return self.client.get(payment.get_absolute_url())

    # ---- many receivers, silence, limits
    def test_the_rest_follows_when_snippe_is_busy(self):
        self.initiate()
        self.api.sends = ["ok", BUSY]
        self.release()
        self.assertEqual(Payout.objects.filter(status="queued").count(), 2)
        self.assertEqual(self.net.status, "sending")
        answer = self.poll().json()
        self.assertEqual((answer["status"], answer["progress"], answer["more"]), ("sending", "0 / 3", False))
        self.assertEqual(len(self.api.records), 3)

    def test_no_more_than_the_limit_in_a_minute(self):
        self.initiate()
        with mock.patch.object(payouts, "PER_MINUTE", 2):
            self.release()
            self.assertEqual(len(self.api.sent()), 2)
            self.assertTrue(self.poll().json()["more"])
            self.assertEqual(len(self.api.sent()), 2)
            self.later(minutes=2)
            call_command("check_payouts", stdout=io.StringIO())
        self.assertEqual(len(self.api.sent()), 3)

    def test_a_lost_answer_is_never_paid_twice(self):
        self.initiate()
        self.api.sends = ["lost after"]
        self.release()
        self.assertEqual(Payout.objects.filter(status="unknown").count(), 1)
        self.poll()  # the others go
        self.later(seconds=90)
        self.poll(action="check")
        self.assertEqual((len(self.api.records), len(self.api.sent())), (3, 3))
        self.assertFalse(Payout.objects.filter(reference="").exists())

    def test_long_in_the_queue_then_lost_is_not_taken_for_unsent(self):
        self.initiate()
        self.api.sends = [BUSY]
        self.release()
        self.later(days=2)
        self.api.sends = ["lost before"]
        self.poll()
        lost = Payout.objects.get(status="unknown")
        self.later(seconds=90)
        self.poll()
        lost.refresh_from_db()
        self.assertEqual(lost.status, "unknown")  # may still turn up: only repeated with the same key
        self.later(seconds=90)
        self.poll(action="check")
        lost.refresh_from_db()
        self.assertEqual(lost.status, "pending")

    def test_stop_takes_back_only_what_was_not_sent(self):
        self.initiate()
        self.api.sends = ["ok", BUSY]
        self.release()
        self.poll(action="stop")
        self.assertEqual((self.net.status, Payout.objects.filter(status="failed").count()), ("sending", 2))
        self.assertEqual(len(self.api.records), 1)
        self.hook(Payout.objects.get(status="pending"), "completed")
        self.net.refresh_from_db()
        self.assertEqual((self.net.status, self.net.lines.filter(state="unpaid").count()), ("waiting", 2))

    # ---- who, and when it is refused
    def test_an_account_changed_after_the_code_was_asked_is_refused(self):
        self.initiate()
        self.client.force_login(self.director)
        self.client.post(reverse("payment_token"), {"ids": [self.net.pk]})
        token = ApprovalToken.objects.latest("pk")
        self.net.lines.filter(name="Juma Ali").update(account_number="+255711111111")
        self.client.post(reverse("payment_confirm", args=[token.pk]), {"ids": [self.net.pk], "code": self.code()})
        self.net.refresh_from_db()
        self.assertEqual((self.net.status, self.api.sent()), ("pending", []))

    def test_switched_off_the_code_is_not_used_up(self):
        self.initiate()
        with override_settings(SNIPPE_ENABLED=False):
            with self.assertRaises(disbursement.NotAllowed):
                disbursement.request_token(self.director, [self.net.pk])
            self.assertNotContains(self.client_page(), "Send the money with Snippe")
        self.assertEqual(PayrollPayment.objects.get(pk=self.net.pk).status, "pending")

    def test_only_payment_people_reach_the_sending(self):
        self.initiate()
        self.api.sends = [BUSY]
        self.release()
        self.client.force_login(self.wema)
        self.assertEqual(self.client.get(reverse("payroll_payment_sending", args=[self.net.pk])).status_code, 403)
        self.assertEqual(self.api.records, {})

    def test_reports_and_queue_count_what_is_paid(self):
        from accounting import company_report
        self.initiate()
        self.release()
        self.end("Wema")
        day = self.payroll.pay_date
        found = company_report.payroll(day, day)
        self.assertEqual(found["paid"], self.net.paid_amount)
        self.assertEqual(found["waiting_amount"], self.payroll.total_cost - self.net.paid_amount)
        self.client.force_login(self.accountant)
        self.assertContains(self.client.get(reverse("payment_queue") + "?tab=payroll"), "Sending the money")
        self.client.force_login(self.director)
        self.assertContains(self.client.get(reverse("approvals") + "?tab=approved"), "being sent with Snippe")
