import re
import time

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from core import tokens
from core.middleware import SESSION_KEY
from employees.models import Employee

PASSWORD = "S3cure-pass!"


def code_in(message):
    return re.search(r"code is: (\d{6})", message.body).group(1)


class SignInCodeTests(TestCase):
    def setUp(self):
        self.user = Employee.objects.create_user("jane@corp.test", PASSWORD, first_name="Jane",
                                                 last_name="Doe", phone="0712345678")

    def sign_in(self, **extra):
        return self.client.post(reverse("signin"), {"username": "jane@corp.test", "password": PASSWORD, **extra})

    def test_password_then_emailed_code(self):
        r = self.sign_in()
        self.assertRedirects(r, reverse("signin_verify"))
        self.assertNotIn("_auth_user_id", self.client.session)  # not signed in yet
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["jane@corp.test"])
        page = self.client.get(reverse("signin_verify"))
        self.assertContains(page, tokens.masked_email("jane@corp.test"))
        self.assertNotContains(page, code_in(mail.outbox[0]))

        r = self.client.post(reverse("signin_verify"), {"code": code_in(mail.outbox[0])})
        self.assertRedirects(r, reverse("home"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_next_url_is_kept(self):
        self.client.post(reverse("signin") + "?next=/leaves/", {"username": "jane@corp.test", "password": PASSWORD,
                                                                 "next": "/leaves/"})
        r = self.client.post(reverse("signin_verify"), {"code": code_in(mail.outbox[0])})
        self.assertRedirects(r, "/leaves/", fetch_redirect_response=False)

    def test_wrong_codes_run_out(self):
        self.sign_in()
        good = code_in(mail.outbox[0])
        bad = "000000" if good != "000000" else "111111"
        r = self.client.post(reverse("signin_verify"), {"code": bad})
        self.assertContains(r, "Wrong code. 4 tries left.")
        for _ in range(4):
            self.client.post(reverse("signin_verify"), {"code": bad})
        r = self.client.post(reverse("signin_verify"), {"code": good})
        self.assertContains(r, "already been used or replaced")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_resend_replaces_the_old_code(self):
        self.sign_in()
        old = code_in(mail.outbox[0])
        r = self.client.post(reverse("signin_verify"), {"resend": "1"}, follow=True)
        self.assertContains(r, "Please wait")
        self.assertEqual(len(mail.outbox), 1)
        session = self.client.session
        session["otp_login"]["sent"] = time.time() - 60
        session.save()
        r = self.client.post(reverse("signin_verify"), {"resend": "1"}, follow=True)
        self.assertContains(r, "A new code has been sent")
        self.assertEqual(len(mail.outbox), 2)
        new = code_in(mail.outbox[1])
        if new != old:
            self.assertContains(self.client.post(reverse("signin_verify"), {"code": old}), "Wrong code")
        r = self.client.post(reverse("signin_verify"), {"code": new})
        self.assertRedirects(r, reverse("home"), fetch_redirect_response=False)

    def test_code_page_needs_a_password_first(self):
        r = self.client.get(reverse("signin_verify"))
        self.assertRedirects(r, reverse("signin"))
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.client.post(reverse("signin"), {"username": "jane@corp.test", "password": "no"}).status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_deactivated_while_waiting(self):
        self.sign_in()
        self.user.is_active = False
        self.user.save()
        r = self.client.post(reverse("signin_verify"), {"code": code_in(mail.outbox[0])})
        self.assertRedirects(r, reverse("signin"))
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(LOGIN_OTP=False)
    def test_codes_can_be_turned_off(self):
        r = self.sign_in()
        self.assertRedirects(r, reverse("home"), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)


class ForgotPasswordTests(TestCase):
    def setUp(self):
        self.user = Employee.objects.create_user("jane@corp.test", PASSWORD, first_name="Jane", last_name="Doe")

    def test_reset_with_emailed_code(self):
        r = self.client.post(reverse("password_reset"), {"email": "JANE@corp.test"})
        self.assertRedirects(r, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        code = code_in(mail.outbox[0])
        r = self.client.post(reverse("password_reset_done"),
                             {"code": code, "new_password1": "Brand-new-pass-7", "new_password2": "Brand-new-pass-7"})
        self.assertRedirects(r, reverse("signin"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Brand-new-pass-7"))
        # The code works once.
        r = self.client.post(reverse("password_reset_done"),
                             {"code": code, "new_password1": "Other-pass-99x", "new_password2": "Other-pass-99x"})
        self.assertContains(r, "Start again")

    def test_wrong_code_keeps_the_old_password(self):
        self.client.post(reverse("password_reset"), {"email": "jane@corp.test"})
        good = code_in(mail.outbox[0])
        r = self.client.post(reverse("password_reset_done"), {"code": "000000" if good != "000000" else "111111",
                             "new_password1": "Brand-new-pass-7", "new_password2": "Brand-new-pass-7"})
        self.assertContains(r, "Wrong code")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_unknown_email_looks_the_same(self):
        r = self.client.post(reverse("password_reset"), {"email": "nobody@corp.test"})
        self.assertRedirects(r, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)
        page = self.client.get(reverse("password_reset_done"))
        self.assertContains(page, "If an active account uses")
        r = self.client.post(reverse("password_reset_done"),
                             {"code": "123456", "new_password1": "Brand-new-pass-7", "new_password2": "Brand-new-pass-7"})
        self.assertContains(r, "Wrong code. 4 tries left.")

    def test_weak_password_is_refused(self):
        self.client.post(reverse("password_reset"), {"email": "jane@corp.test"})
        r = self.client.post(reverse("password_reset_done"),
                             {"code": code_in(mail.outbox[0]), "new_password1": "123", "new_password2": "123"})
        self.assertContains(r, "too short")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))


@override_settings(IDLE_TIMEOUT_MINUTES=10)
class IdleTimeoutTests(TestCase):
    def setUp(self):
        self.user = Employee.objects.create_user("jane@corp.test", PASSWORD, first_name="Jane", last_name="Doe")
        self.client.force_login(self.user)

    def idle_for(self, seconds):
        session = self.client.session
        session[SESSION_KEY] = time.time() - seconds
        session.save()

    def test_active_session_stays(self):
        r = self.client.get(reverse("notifications"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'data-idle="600"')
        self.idle_for(9 * 60)
        self.assertEqual(self.client.get(reverse("notifications")).status_code, 200)

    def test_signed_out_after_the_limit(self):
        self.client.get(reverse("notifications"))
        self.idle_for(11 * 60)
        r = self.client.get(reverse("notifications"))
        self.assertRedirects(r, reverse("signin") + "?next=" + reverse("notifications"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(self.client.get(reverse("signin")), "without activity")

    def test_ping_keeps_the_session_and_reports_sign_out(self):
        self.client.get(reverse("notifications"))
        self.idle_for(5 * 60)
        self.assertEqual(self.client.post(reverse("session_ping")).status_code, 204)
        self.assertLess(time.time() - self.client.session[SESSION_KEY], 5)
        self.idle_for(11 * 60)
        self.assertEqual(self.client.post(reverse("session_ping")).status_code, 401)

    def test_browser_sign_out_says_why(self):
        r = self.client.post(reverse("signout"), {"reason": "idle"}, follow=True)
        self.assertContains(r, "after 10 minutes without activity")

    @override_settings(IDLE_TIMEOUT_MINUTES=0)
    def test_zero_turns_it_off(self):
        self.client.get(reverse("notifications"))
        self.idle_for(10 * 3600)
        r = self.client.get(reverse("notifications"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "idle-dialog")
