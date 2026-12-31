"""
One-time codes: a short code sent by SMS (or by email, for signing in and
resetting a password) that a person must type to
confirm a sensitive action, such as releasing payroll money.

A token belongs to one person and one purpose, and is tied to exactly what is
being approved (the "subject", e.g. a fingerprint of the payments and their
amounts): if that changes after the code was sent, the code no longer works.
Codes are stored only as a keyed hash, expire after a few minutes, allow a few
wrong tries and work once.
"""
import secrets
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


def issue(user, purpose, subject, summary, needs_code=True):
    """Make a new code for this person and send it to their phone. Any earlier unused code they
    had for the same purpose stops working. Returns the ApprovalToken (without the code).
    `needs_code=False`: nothing is sent, the token only marks what is to be confirmed (see verify)."""
    if needs_code and delivers_for_real() and not user.phone:
        raise TokenError(gettext("Your profile has no phone number to send the code to. Ask HR to add one."))
    token, code = _create(user, purpose, subject, user.phone or "")
    minutes = int(lifetime().total_seconds() // 60)
    if needs_code:
        try:
            send_sms(user.phone, f"{code} is your approval code: {summary}. It works once, for {minutes} minutes. "
                                 "Never share it with anyone.")
        except SmsError as error:
            raise TokenError(str(error))
    return token


def masked_email(email):
    name, _, domain = (email or "").partition("@")
    if not domain:
        return email or ""
    shown = name[:2] if len(name) > 3 else name[:1]
    return f"{shown}{'•' * max(3, len(name) - len(shown))}@{domain}"


def email_minutes():
    return getattr(settings, "OTP_MINUTES", 10) or 10


def issue_by_email(user, purpose, subject, email_subject, what):
    """Make a new code and email it to the person. `what` finishes the sentence
    "Use this code to …". Returns the ApprovalToken (without the code)."""
    if not user.email:
        raise TokenError(gettext("This account has no email address to send the code to."))
    minutes = email_minutes()
    token, code = _create(user, purpose, subject, "email", minutes=minutes)
    company = CompanySettings.load().name
    body = "\n".join([
        f"Hello {user.first_name or 'there'},",
        "",
        f"Your verification code is: {code}",
        "",
        f"Use this code to {what}. It works once, for {minutes} minutes.",
        "Never share it with anyone: our staff will never ask you for it.",
        "",
        "If you did not ask for this code, you can ignore this email; someone may have typed "
        "your email address by mistake. If it keeps happening, change your password.",
        "",
        company,
    ])
    send_mail(email_subject.format(code=code, company=company), body, settings.DEFAULT_FROM_EMAIL, [user.email])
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
