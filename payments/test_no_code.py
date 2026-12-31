"""PAYMENT_OTP=false: payments are confirmed without a code. All the other checks stay."""
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from core import sms, tokens
from core.models import ApprovalToken
from finance.models import Expense
from payroll import tests as payroll_tests
from payroll.tests import line_data

from . import snippe
from .test_snippe import ON, FakeSnippe
from .tests import FlowBase


@override_settings(PAYMENT_OTP=False)
class RequestWithoutCodeTests(FlowBase):
    def ready(self, **extra):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        sms.outbox.clear()
        self.act(self.accountant, req, "prepare", **{"method": "bank", "institution": "CRDB Bank", "account_name": "Sara T",
                                                     "account_number": "01502233", **extra})
        req.refresh_from_db()
        self.assertEqual(req.status, "ready")
        return req

    def page(self, req):
        self.as_(self.accountant)
        return self.client.get(req.get_absolute_url())

    def pay(self, user, req, shown):
        self.as_(user)
        r = self.client.post(reverse("request_act", args=[req.pk, "release"]), {"code": shown}, follow=True)
        req.refresh_from_db()
        return r

    def test_the_accountant_checks_and_pays(self):
        req = self.ready()
        page = self.page(req)
        self.assertNotContains(page, "SMS")
        self.assertNotContains(page, "Send code")
        shown = page.context["release_form"]["code"].value()
        self.assertContains(page, shown)
        self.pay(self.director, req, shown)
        self.assertEqual(req.status, "ready")  # still only a payment officer
        self.pay(self.accountant, req, shown)
        self.assertEqual((req.status, Expense.objects.count()), ("paid", 1))
        self.assertIn("without a code", Expense.objects.get().notes)
        self.pay(self.accountant, req, shown)
        self.assertEqual(Expense.objects.count(), 1)
        self.assertEqual((sms.outbox, ApprovalToken.objects.count()), ([], 0))

    def test_details_changed_since_the_page_was_opened_are_not_paid(self):
        req = self.ready()
        shown = self.page(req).context["release_form"]["code"].value()
        self.act(self.accountant, req, "prepare", method="bank", institution="NMB Bank", account_name="Other", account_number="999888")
        for old in (shown, "", "123456"):
            self.assertContains(self.pay(self.accountant, req, old), "have just changed")
            self.assertEqual(req.status, "ready")

    @override_settings(**{**ON, "PAYMENT_OTP": False})
    def test_snippe_sends_it_after_the_confirmation(self):
        api = FakeSnippe()
        with mock.patch.object(snippe, "_opener", api):
            req = self.ready(via_snippe="on")
            self.assertEqual(api.sent(), [])
            self.pay(self.accountant, req, self.page(req).context["release_form"]["code"].value())
        self.assertEqual((req.status, len(api.sent())), ("sending", 1))


class CodeSettingTests(FlowBase):
    @override_settings(PAYMENT_OTP=False)
    def test_sign_in_codes_are_still_checked(self):
        token = tokens.issue_by_email(self.accountant, "login", "x", "{code}", "sign in")
        with self.assertRaises(tokens.TokenError):
            tokens.verify(token.pk, self.accountant, "login", "x", "")

    def test_a_confirmation_does_not_replace_a_code(self):
        req = RequestWithoutCodeTests.ready(self)
        from . import services
        with self.assertRaises(services.NotAllowed):
            services.release(req, self.accountant, services.fingerprint(req))

    @override_settings(SMS_BACKEND="nextsms", OTP_BY_EMAIL=False)
    def test_a_provider_that_is_not_connected_is_explained(self):
        self.accountant.phone = "0712000111"
        self.accountant.save()
        with self.assertLogs("core.tokens", "ERROR") as logs, \
                self.assertRaisesMessage(tokens.TokenError, "could not send the code by SMS"):
            tokens.issue(self.accountant, "request-payment", "x", "pay")
        self.assertIn("Unknown SMS_BACKEND", logs.output[0])


class PayrollWithoutCodeTests(TestCase):
    payment = payroll_tests.DisbursementTests.payment

    def test_the_director_confirms_and_everything_else_is_still_checked(self):
        payroll_tests.DisbursementTests.setUp(self)
        net = self.payment("net")
        net.lines.filter(name="Neema Nyoni").update(method="mobile", institution="M-Pesa", account_number="+255765444555")
        self.client.force_login(self.accountant)
        self.client.post(net.get_absolute_url(), {**line_data(net), "action": "pay"})
        sms.outbox.clear()
        with override_settings(PAYMENT_OTP=False):
            self.client.force_login(self.director)
            self.assertNotContains(self.client.get(reverse("approvals")), "SMS")
            url = self.start(net)
            page = self.client.get(url, {"ids": [net.pk]})
            self.assertNotContains(page, "6-digit")
            self.assertNotContains(page, "SMS")
            juma = net.lines.get(name="Juma Ali")
            juma.account_number = "+255711111111"
            juma.save()  # changed after the page was opened
            self.client.post(url, {"ids": [net.pk]})
            net.refresh_from_db()
            self.assertEqual(net.status, "pending")
            self.client.force_login(self.accountant)
            self.assertEqual(self.client.post(url, {"ids": [net.pk]}).status_code, 403)
            self.client.force_login(self.director)
            url = self.start(net)
            self.client.post(url, {"ids": [net.pk]})
            net.refresh_from_db()
            self.assertEqual((net.status, net.approved_by), ("paid", self.director))
        self.assertEqual(sms.outbox, [])

    def start(self, net):
        self.client.post(reverse("payment_token"), {"ids": [net.pk]})
        return reverse("payment_confirm", args=[ApprovalToken.objects.latest("pk").pk])
