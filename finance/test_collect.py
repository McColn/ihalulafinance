"""Collecting money with Snippe. A pretend Snippe answers; nothing leaves this computer."""
import hashlib
import hmac
import io
import json
import time
import urllib.error
from datetime import timedelta
from decimal import Decimal as D
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounting import ledger
from core.models import Notification
from employees.models import Employee
from payments import snippe

from . import collect
from .models import Collection, Expense, Income

ON = dict(SNIPPE_ENABLED=True, SNIPPE_API_KEY="snp_test_secret", SNIPPE_WEBHOOK_SECRET="whsec_test", PRODUCTION=False,
          SNIPPE_WEBHOOK_URL="https://hr.example.com/webhooks/snippe/", SNIPPE_BASE_URL="https://snippe.invalid")


class FakeSnippe:
    def __init__(self):
        self.asked, self.records, self.next = [], [], []

    def open(self, request, timeout=None):
        path = request.full_url.split("snippe.invalid", 1)[1]
        if request.get_method() == "POST":
            body = json.loads(request.data)
            self.asked.append(body)
            how = self.next.pop(0) if self.next else "ok"
            if how == "lost before":
                raise TimeoutError
            if how == "refused":
                text = json.dumps({"error_code": "validation_error", "message": "bad phone"}).encode()
                raise urllib.error.HTTPError(request.full_url, 400, "", {}, io.BytesIO(text))
            if how != "same":
                self.records.append({"reference": f"pay-{len(self.records) + 1}", "status": "pending", "metadata": body["metadata"],
                                     "amount": {"value": body["details"]["amount"], "currency": "TZS"},
                                     "created_at": timezone.now().isoformat()})
            if how == "lost after":
                raise TimeoutError
            return self.answer(self.records[-1])
        if path.startswith("/v1/payments?"):
            return self.answer({"items": self.records[::-1], "total": len(self.records)})
        record = next(r for r in self.records if path == f"/v1/payments/{r['reference']}")
        return self.answer({k: v for k, v in record.items() if k != "settlement"})  # as documented: no fee here

    @staticmethod
    def answer(data):
        return io.BytesIO(json.dumps({"status": "success", "data": data}).encode())


@override_settings(**ON)
class CollectTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("root@corp.test", "x", first_name="Root", last_name="T")
        self.client.force_login(self.admin)
        self.api = FakeSnippe()
        patch = mock.patch.object(snippe, "_opener", self.api)
        patch.start()
        self.addCleanup(patch.stop)

    def ask(self, **extra):
        data = {"title": "Website", "amount": "50,000", "category": "fees", "customer": "Neema Joseph Laizer", "phone": "0754 111 222"}
        self.page = self.client.post(reverse("income_collect"), {**data, **extra})
        return Collection.objects.first()

    def hook(self, item, status, live=False, secret="whsec_test", **data):
        body = json.dumps({"type": f"payment.{status}", "livemode": live, "data": {
            "reference": item.reference, "status": status, "amount": {"value": int(item.amount), "currency": "TZS"},
            "settlement": {"fees": {"value": 1000, "currency": "TZS"}}, **data}}).encode()
        stamp = str(int(time.time()))
        signature = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        r = self.client.post("/webhooks/snippe/", body, content_type="application/json",
                             headers={"X-Webhook-Timestamp": stamp, "X-Webhook-Signature": signature})
        item.refresh_from_db()
        return r.status_code

    def test_paid_on_the_phone_is_recorded_once(self):
        item = self.ask(email="n@example.com")
        self.assertRedirects(self.page, reverse("income_collection", args=[item.pk]))
        body = self.api.asked[0]
        self.assertEqual((body["phone_number"], body["details"], body["customer"], body["webhook_url"]),
                         ("255754111222", {"amount": 50000, "currency": "TZS"},
                          {"firstname": "Neema", "lastname": "Joseph Laizer", "email": "n@example.com"}, ON["SNIPPE_WEBHOOK_URL"]))
        self.assertNotIn("Website", json.dumps(body))
        self.assertEqual((item.status, Income.objects.count()), ("pending", 0))
        self.assertContains(self.client.get(reverse("income_collection", args=[item.pk])), "data-payout-watch")
        for _ in range(2):  # told twice
            self.assertEqual(self.hook(item, "completed"), 200)
        income = Income.objects.get()
        self.assertEqual((income.amount, income.category, income.method, income.received_from, income.reference, income.title),
                         (D(50000), "fees", "mobile", "Neema Joseph Laizer", "pay-1", "[TEST] Website"))
        self.assertEqual(Expense.objects.get().amount, D(1000))
        self.assertEqual(Notification.objects.filter(recipient=self.admin).count(), 1)
        # In the books: 50,000 in mobile money, less the fee.
        accounts = ledger.system_accounts()
        moved = sum((line.debit - line.credit for t in ledger.transactions(timezone.localdate()) for line in t.lines
                     if line.account == accounts["mobile"]), D(0))
        self.assertEqual(moved, D(49000))
        for url in (reverse("income_collection", args=[item.pk]), reverse("income_collect"), reverse("income_list")):
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_not_paid_records_nothing_and_can_be_asked_again(self):
        item = self.ask()
        self.hook(item, "cancelled")
        self.assertEqual((item.status, Income.objects.count()), ("cancelled", 0))
        self.assertContains(self.client.get(reverse("income_collection", args=[item.pk])), "Ask again")
        form = self.client.get(reverse("income_collect") + f"?again={item.pk}").context["form"]
        self.assertEqual((form["customer"].value(), form["phone"].value()), ("Neema Joseph Laizer", "255754111222"))
        self.hook(item, "completed")  # the network confirmed late: it is paid
        self.assertEqual((item.status, Income.objects.count()), ("completed", 1))

    def test_the_page_and_the_command_find_out_with_the_fee(self):
        item = self.ask()
        self.api.records[0].update(status="completed", settlement={"fees": {"value": 700, "currency": "TZS"}})
        Collection.objects.update(checked_at=None)
        r = self.client.get(reverse("income_collection", args=[item.pk]), headers={"X-Requested-With": "fetch"})
        self.assertEqual(r.json(), {"status": "completed"})
        call_command("check_payouts", stdout=io.StringIO())
        self.assertEqual((Income.objects.count(), Expense.objects.get().amount), (1, D(700)))

    def test_no_answer(self):
        self.api.next = ["lost after"]
        item = self.ask()
        self.assertEqual((item.status, item.reference), ("unknown", ""))
        collect.check(item)
        self.assertEqual((item.status, item.reference), ("pending", "pay-1"))
        self.api.next = ["lost before"]
        item = self.ask(amount="70000")
        collect.check(item)
        self.assertEqual(item.status, "unknown")  # it may still show up
        Collection.objects.filter(pk=item.pk).update(created_at=timezone.now() - timedelta(minutes=20))
        item.refresh_from_db()
        collect.check(item)
        self.assertEqual((item.status, len(self.api.asked)), ("failed", 2))

    def test_refused(self):
        self.api.next = ["refused"]
        item = self.ask()
        self.assertEqual((item.status, Income.objects.count()), ("failed", 0))
        self.assertContains(self.client.get(reverse("income_collection", args=[item.pk])), "bad phone")

    def test_one_payment_is_never_two_records(self):
        first = self.ask()
        self.ask()  # a double click
        self.assertEqual((Collection.objects.count(), len(self.api.asked)), (1, 1))
        # Snippe itself answers with the earlier payment.
        Collection.objects.update(created_at=timezone.now() - timedelta(seconds=95))
        self.api.next = ["same"]
        second = self.ask()
        self.assertEqual((second.status, second.reference), ("failed", ""))
        self.hook(first, "completed")
        self.assertEqual(Income.objects.count(), 1)

    def test_taken_back_and_messages_that_do_not_count(self):
        item = self.ask()
        self.assertEqual(self.hook(item, "completed", secret="wrong"), 400)
        self.hook(item, "completed", live=True)
        self.hook(item, "completed", amount={"value": 1, "currency": "TZS"})
        self.assertEqual((item.status, Income.objects.count()), ("pending", 0))
        self.hook(item, "completed")
        self.hook(item, "reversed")
        self.assertEqual((item.status, item.income, Income.objects.count()), ("reversed", None, 0))

    def test_form_and_settings(self):
        for wrong, field in [({"phone": "+44 7700 900123"}, "phone"), ({"amount": "499"}, "amount"), ({"amount": "600.50"}, "amount"),
                             ({"customer": ""}, "customer")]:
            self.ask(**wrong)
            self.assertEqual(set(self.page.context["form"].errors), {field}, wrong)
        for change in ({"SNIPPE_ENABLED": False}, {"SNIPPE_API_KEY": ""}, {"PRODUCTION": True}):
            with override_settings(**change):
                self.ask()
                self.assertContains(self.page, "SNIPPE_")
        self.assertEqual((Collection.objects.count(), self.api.asked), (0, []))
        self.assertEqual(reverse("income_collect"), "/finance/money-in/new/")  # what opens first
        for here, other in (("income_collect", "income_add"), ("income_add", "income_collect")):
            self.assertContains(self.client.get(reverse(here)), f'href="{reverse(other)}"')

    def test_only_those_who_record_money_in(self):
        item = self.ask()
        self.client.force_login(Employee.objects.create_user("s@corp.test", "x", first_name="S", last_name="T"))
        for url in (reverse("income_collect"), reverse("income_collection", args=[item.pk])):
            self.assertEqual(self.client.get(url).status_code, 403)
