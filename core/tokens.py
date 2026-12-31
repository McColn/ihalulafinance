"""
One-time codes: a short code that a person must type to sign in, or to confirm a
sensitive action such as releasing payroll money. It goes by email and by SMS, whichever
of OTP_BY_EMAIL and OTP_BY_SMS is on; a code to reset a password goes by email only.

A token belongs to one person and one purpose, and is tied to exactly what is
being approved (the "subject", e.g. a fingerprint of the payments and their
amounts): if that changes after the code was sent, the code no longer works.
Codes are stored only as a keyed hash, expire after a few minutes, allow a few
wrong tries and work once.
"""
import logging
import secrets
import smtplib
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import ApprovalToken, CompanySettings
from .sms import SmsError, delivers_for_real, send_sms
from django.utils.translation import gettext

CODE_LENGTH = 6
MAX_ATTEMPTS = 5
MAIL_ERRORS = (smtplib.SMTPException, OSError)

log = logging.getLogger("core.tokens")


class TokenError(Exception):
    pass


def lifetime():
    return timedelta(minutes=getattr(settings, "APPROVAL_TOKEN_MINUTES", 10))


def _hash(token, code):
    return salted_hmac(f"core.tokens.{token.pk}", code.strip(), algorithm="sha256").hexdigest()


def masked_phone(phone):
    phone = phone or ""
    return f"{phone[:4]}•••••{phone[-3:]}" if len(phone) > 7 else phone


def _create(user, purpose, subject, sent_to, minutes=None):
    """Store a new code (hashed) and return (token, code). Earlier unused codes of the same
    person and purpose stop working."""
    code = "".join(secrets.choice("0123456789") for _ in range(CODE_LENGTH))
    now = timezone.now()
    span = timedelta(minutes=minutes) if minutes else lifetime()
    with transaction.atomic():
        ApprovalToken.objects.filter(user=user, purpose=purpose, used_at__isnull=True).update(used_at=now)
        token = ApprovalToken.objects.create(user=user, purpose=purpose, subject=subject,
                                             sent_to=sent_to[:20], expires_at=now + span)
        token.code_hash = _hash(token, code)
        token.save(update_fields=["code_hash"])
    return token, code


def channels():
    """(by email, by SMS): how sign-in and payment codes are sent."""
    by_sms = settings.OTP_BY_SMS
    return settings.OTP_BY_EMAIL or not by_sms, by_sms


def channels_label():
    by_email, by_sms = channels()
    if by_email and by_sms:
        return gettext("by email and SMS")
    return gettext("by email") if by_email else gettext("by SMS")


def destination(token):
    """Where a code really went, for the person who waits for it: "ju•••@corp.test, +255•••••678"."""
    parts = [masked_email(token.user.email)] if token.sent_to.startswith("@") else []
    phone = token.sent_to.lstrip("@")
    if phone:
        parts.append(masked_phone(phone))
    return ", ".join(parts) or gettext("the server console (SMS is not connected yet)")


def _deliver(token, code, minutes, email_subject, what, sms_text, warning):
    """Send the code every way that is on. One that arrives is enough: a problem with the mail server
    or the SMS company must not stop someone who got the code the other way. TokenError if none did."""
    user, (by_email, by_sms) = token.user, channels()
    sent, problems = "", []
    if by_email:
        if not user.email:
            problems.append(gettext("This account has no email address to send the code to."))
        else:
            try:
                _send_email(user, code, email_subject, what, minutes, warning)
                sent = "@"
            except MAIL_ERRORS:
                log.exception("Could not email a code to user %s", user.pk)
                problems.append(gettext("We could not send the code by email just now. Try again in a moment, or ask your administrator."))
    if by_sms:
        if delivers_for_real() and not user.phone:
            problems.append(gettext("Your profile has no phone number to send the code to. Ask HR to add one."))
        else:
            try:
                send_sms(user.phone, sms_text)
                sent += user.phone if delivers_for_real() else ""
            except SmsError as error:
                log.error("Could not send a code by SMS to user %s: %s", user.pk, error)
                problems.append(gettext("We could not send the code by SMS just now. Try again in a moment, or ask your administrator."))
    if problems and not sent:
        token.delete()  # nobody knows this code
        raise TokenError(" ".join(problems))
    token.sent_to = sent[:20]
    token.save(update_fields=["sent_to"])


def issue(user, purpose, subject, summary, needs_code=True):
    """Make a new code for this person to confirm something, and send it. Any earlier unused code they
    had for the same purpose stops working. Returns the ApprovalToken (without the code).
    `needs_code=False`: nothing is sent, the token only marks what is to be confirmed (see verify)."""
    token, code = _create(user, purpose, subject, "")
    if needs_code:
        minutes = int(lifetime().total_seconds() // 60)
        _deliver(token, code, minutes, "{code} is your {company} payment code", summary,
                 f"{code} is your approval code: {summary}. It works once, for {minutes} minutes. "
                 "Never share it with anyone.",
                 "If you did not ask for this code, someone else may be using your account: change your "
                 "password and tell your administrator.")
    return token


def issue_login(user, subject):
    """Make a new sign-in code and send it."""
    minutes = email_minutes()
    token, code = _create(user, "login", subject, "", minutes=minutes)
    _deliver(token, code, minutes, "{code} is your {company} sign-in code", "finish signing in",
             f"{code} is your {CompanySettings.load().name} sign-in code. It works once, for {minutes} minutes. "
             "Never share it with anyone.",
             "If you did not ask for this code, someone else knows your password: change it.")
    return token


def masked_email(email):
    name, _, domain = (email or "").partition("@")
    if not domain:
        return email or ""
    shown = name[:2] if len(name) > 3 else name[:1]
    return f"{shown}{'•' * max(3, len(name) - len(shown))}@{domain}"


def email_minutes():
    return getattr(settings, "OTP_MINUTES", 10) or 10


def _send_email(user, code, subject, what, minutes, warning):
    company = CompanySettings.load().name
    body = "\n".join([
        f"Hello {user.first_name or 'there'},",
        "",
        f"Your verification code is: {code}",
        "",
        f"Use this code to {what}. It works once, for {minutes} minutes.",
        "Never share it with anyone: our staff will never ask you for it.",
        "",
        warning,
        "",
        company,
    ])
    send_mail(subject.format(code=code, company=company), body, settings.DEFAULT_FROM_EMAIL, [user.email])


def issue_by_email(user, purpose, subject, email_subject, what):
    """Make a new code and send it by email only, whatever the settings (to reset a password). `what`
    finishes the sentence "Use this code to …". Returns the ApprovalToken (without the code)."""
    if not user.email:
        raise TokenError(gettext("This account has no email address to send the code to."))
    minutes = email_minutes()
    token, code = _create(user, purpose, subject, "@", minutes=minutes)
    _send_email(user, code, email_subject, what, minutes,
                "If you did not ask for this code, you can ignore this email; someone may have typed "
                "your email address by mistake. If it keeps happening, change your password.")
    return token


def verify(token_id, user, purpose, subject, code, needs_code=True):
    """Check a code typed by the person. Uses it up on success; raises TokenError otherwise.
    `needs_code=False` (only for payments, when PAYMENT_OTP=false) checks everything but the code: that it is
    the same person, a few minutes ago, once, and that what they confirm has not changed."""
    code = "".join((code or "").split())
    with transaction.atomic():
        token = (ApprovalToken.objects.select_for_update()
                 .filter(pk=token_id, user=user, purpose=purpose).first())
        if token is None:
            problem = "This code is not yours or does not exist. Request a new one."
        elif token.used_at:
            problem = "This code has already been used or replaced. Request a new one."
        elif token.expires_at <= timezone.now():
            problem = "The code has expired. Request a new one."
        elif token.attempts >= MAX_ATTEMPTS:
            problem = "Too many wrong tries. Request a new code."
        elif not constant_time_compare(token.subject, subject):
            problem = "What you are approving changed after the code was sent. Request a new code."
        elif needs_code and not (code.isdigit() and constant_time_compare(token.code_hash, _hash(token, code))):
            token.attempts += 1
            left = MAX_ATTEMPTS - token.attempts
            if not left:
                token.used_at = timezone.now()
            token.save(update_fields=["attempts", "used_at"])
            problem = (f"Wrong code. {left} tr{'ies' if left != 1 else 'y'} left." if left
                       else "Wrong code. Too many wrong tries: request a new code.")
        else:
            token.used_at = timezone.now()
            token.save(update_fields=["used_at"])
            return token
    # Raised outside the transaction, so a wrong try is still counted.
    raise TokenError(problem)
