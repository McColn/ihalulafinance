"""Sign-in and payment codes by email and SMS (OTP_BY_EMAIL, OTP_BY_SMS), and the Beem gateway."""
import base64
import io
import json
import re
import urllib.error
from unittest import mock

from django.core import mail
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from employees.models import Employee

from . import sms, tokens
from .models import ApprovalToken

BEEM = dict(SMS_BACKEND="beem", SMS_API_KEY="key1", SMS_API_SECRET="secret1", SMS_SENDER_ID="MYCO")
OK = {"successful": True, "request_id": 67, "code": 100, "message": "Message Submitted Successfully", "valid": 1,
      "invalid": 0, "duplicates": 0}


class Beem:
    """Stands in for Beem's server."""

    def __init__(self, answer=None, status=200, error=None):
        self.answer, self.status, self.error, self.requests = answer or OK, status, error, []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.error:
            raise self.error
        raw = io.BytesIO(json.dumps(self.answer).encode())
        if self.status >= 400:
            raise urllib.error.HTTPError(request.full_url, self.status, "refused", {}, raw)
        return raw

    def body(self):
        return json.loads(self.requests[-1].data)

    def on(self):
        return mock.patch("core.sms.urllib.request.urlopen", self)


class CodesTestCase(TestCase):
    def setUp(self):
        self.user = Employee.objects.create_user("jane@corp.test", "x", first_name="Jane", last_name="Doe", phone="0712345678")
        sms.outbox.clear()

    def sign_in(self):
        return self.client.post(reverse("signin"), {"username": "jane@corp.test", "password": "x"}, follow=True)

    def emailed(self):
        return re.search(r"code is: (\d{6})", mail.outbox[-1].body).group(1)


@override_settings(SMS_BACKEND="locmem", LOGIN_OTP=True)
class ChannelTests(CodesTestCase):
    def test_both_carry_the_same_sign_in_code(self):
        self.sign_in()
        self.assertEqual((len(mail.outbox), len(sms.outbox)), (1, 1))
        self.assertEqual(sms.outbox[0]["to"], "+255712345678")
        code = sms.outbox[0]["text"][:6]
        self.assertEqual(code, self.emailed())
        self.client.post(reverse("signin_verify"), {"code": code})
        self.assertIn("_auth_user_id", self.client.session)

    def test_payment_code_by_both(self):
        token = tokens.issue(self.user, "request-payment", "s", "pay DKZ-1")
        self.assertEqual(sms.outbox[0]["text"][:6], self.emailed())
        self.assertIn("pay DKZ-1", mail.outbox[0].body)
        tokens.verify(token.pk, self.user, "request-payment", "s", self.emailed())

    def test_each_way_only_when_true(self):
        for by_email, by_sms, sent in ((True, False, (1, 0)), (False, True, (0, 1)), (False, False, (1, 0))):
            with self.settings(OTP_BY_EMAIL=by_email, OTP_BY_SMS=by_sms):
                for make in (lambda: tokens.issue_login(self.user, "n"), lambda: tokens.issue(self.user, "p", "s", "pay")):
                    mail.outbox.clear()
                    sms.outbox.clear()
                    make()
                    self.assertEqual((len(mail.outbox), len(sms.outbox)), sent)

    @override_settings(LOGIN_OTP=False)
    def test_nothing_is_sent_when_sign_in_codes_are_off(self):
        self.sign_in()
        self.assertEqual((mail.outbox, sms.outbox), ([], []))
        self.assertIn("_auth_user_id", self.client.session)

    def test_password_reset_stays_on_email(self):
        self.client.post(reverse("password_reset"), {"email": "jane@corp.test"})
        self.assertEqual((len(mail.outbox), sms.outbox), (1, []))


@override_settings(LOGIN_OTP=True, **BEEM)
class BeemTests(CodesTestCase):
    def test_what_beem_receives(self):
        beem = Beem()
        with beem.on():
            page = self.sign_in()
        request = beem.requests[0]
        self.assertEqual((request.full_url, request.get_method()), ("https://apisms.beem.africa/v1/send", "POST"))
        self.assertEqual(request.get_header("Authorization"), "Basic " + base64.b64encode(b"key1:secret1").decode())
        body = beem.body()
        self.assertEqual((body["source_addr"], body["encoding"]), ("MYCO", 0))
        self.assertEqual(body["recipients"], [{"recipient_id": 1, "dest_addr": "255712345678"}])
        self.assertTrue(body["message"].startswith(self.emailed()))
        for where in ("ja•••@corp.test", "+255•••••678"):
            self.assertContains(page, where)

    def test_one_way_failing_does_not_stop_the_other(self):
        for beem in (Beem({"code": 102, "message": "Insufficient balance"}, 400), Beem(error=TimeoutError()),
                     Beem({**OK, "valid": 0, "invalid": 1})):
            with beem.on(), self.assertLogs("core.tokens", "ERROR"):
                token = tokens.issue_login(self.user, "n")
            self.assertEqual(token.sent_to, "@")
        with Beem().on(), self.assertLogs("core.tokens", "ERROR"), \
                mock.patch("core.tokens.send_mail", side_effect=OSError("down")):
            self.assertEqual(tokens.issue_login(self.user, "n").sent_to, "+255712345678")

    def test_both_failing_is_said_and_leaves_no_code(self):
        with Beem(error=OSError("down")).on(), self.assertLogs("core.tokens", "ERROR"), \
                mock.patch("core.tokens.send_mail", side_effect=OSError("down")):
            page = self.sign_in()
        self.assertContains(page, "could not send the code by email")
        self.assertContains(page, "could not send the code by SMS")
        self.assertEqual(ApprovalToken.objects.count(), 0)

    def test_no_phone_number(self):
        Employee.objects.update(phone=None)
        self.user.refresh_from_db()
        beem = Beem()
        with beem.on():
            self.assertEqual(tokens.issue_login(self.user, "n").sent_to, "@")
            with self.settings(OTP_BY_EMAIL=False), self.assertRaisesMessage(tokens.TokenError, "no phone number"):
                tokens.issue_login(self.user, "n")
        self.assertEqual(beem.requests, [])

    def test_unusual_letters_are_made_plain(self):
        beem = Beem()
        with beem.on():
            sms.send_sms("+255712345678", "pay José – “Duka”…")
        self.assertEqual(beem.body()["message"], 'pay Jose - "Duka"...')

    def test_problems_never_show_the_secret(self):
        for beem in (Beem({"code": 120, "message": "Invalid Authentication Parameters"}, 401), Beem(error=OSError("secret1"))):
            with beem.on(), self.assertRaises(sms.SmsError) as caught:
                sms.send_sms("+255712345678", "x")
            self.assertNotIn("secret1", str(caught.exception))
        with self.settings(SMS_API_SECRET=""), self.assertRaisesMessage(sms.SmsError, "SMS_API_SECRET missing"):
            sms.send_sms("+255712345678", "x")

    def test_the_test_command(self):
        beem, out = Beem(), io.StringIO()
        with beem.on():
            call_command("send_test_sms", "0712 345 678", stdout=out)
        self.assertEqual(beem.body()["recipients"][0]["dest_addr"], "255712345678")
        self.assertIn("accepted", out.getvalue())
        with Beem({"code": 111, "message": "Invalid Sender ID"}, 400).on(), \
                self.assertRaisesMessage(CommandError, "Invalid Sender ID"):
            call_command("send_test_sms", "0712345678")
