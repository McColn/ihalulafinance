"""The sign-in code sent by email: 6 digits, works once, for LOGIN_OTP_MINUTES (4)."""
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from core import tokens
from core.models import ApprovalToken, CompanySettings

PURPOSE = SUBJECT = "login"
RESEND_SECONDS = 45
MAX_CODES = 5  # per 15 minutes
log = logging.getLogger("accounts.otp")


class OtpError(Exception):
    pass


def _mine(user):
    return ApprovalToken.objects.filter(user=user, purpose=PURPOSE).order_by("-created_at", "-pk")


def send(user, lang="en"):
    now = timezone.now()
    last = _mine(user).first()
    if last and last.used_at is None and (now - last.created_at).total_seconds() < RESEND_SECONDS:
        raise OtpError("A code was just sent. Wait a moment before asking for a new one.")
    if _mine(user).filter(created_at__gt=now - timedelta(minutes=15)).count() >= MAX_CODES:
        raise OtpError("Too many codes were requested. Try again after 15 minutes.")
    code = "".join(secrets.choice("0123456789") for _ in range(6))
    _mine(user).filter(used_at__isnull=True).update(used_at=now)
    minutes = settings.LOGIN_OTP_MINUTES
    token = ApprovalToken.objects.create(user=user, purpose=PURPOSE, subject=SUBJECT,
                                         expires_at=now + timedelta(minutes=minutes))
    token.code_hash = tokens._hash(token, code)
    token.save(update_fields=["code_hash"])
    company = CompanySettings.load().name
    if lang == "sw":
        subject = f"{company}: namba yako ya kuingia"
        body = (f"Habari {user.first_name},\n\nNamba yako ya kuingia (OTP) ni: {code}\n\n"
                f"Inatumika mara moja, ndani ya dakika {minutes}. Usimpe mtu yeyote.")
    else:
        subject = f"{company}: your sign-in code"
        body = (f"Hello {user.first_name},\n\nYour sign-in code (OTP) is: {code}\n\n"
                f"It works once, for {minutes} minutes. Never share it with anyone.")
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
    except Exception:
        log.exception("Could not email the sign-in code to user %s", user.pk)
        token.delete()
        raise OtpError("The code could not be emailed. Please try again, or contact your administrator.")


def verify(user, code):
    token = _mine(user).filter(used_at__isnull=True).first()
    if token is None:
        raise OtpError("This code can no longer be used. Request a new one.")
    try:
        tokens.verify(token.pk, user, PURPOSE, SUBJECT, code)
    except tokens.TokenError as error:
        raise OtpError(str(error))


def masked_email(email):
    name, _, domain = email.partition("@")
    return f"{name[:2]}•••@{domain}"
