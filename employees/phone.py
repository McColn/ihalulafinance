"""
Phone numbers are stored in one international form, e.g. "+255712345678",
so a number typed as "0712 345 678", "255712345678" or "+255 712 345 678"
always finds the same employee (at sign-in, in search and for uniqueness).
"""
import re

from django.conf import settings


def normalize_phone(value):
    """Return "+<digits>" or "" when the value holds no usable number."""
    value = (value or "").strip()
    if not value:
        return ""
    digits = re.sub(r"\D", "", value)
    if value.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0") and settings.PHONE_COUNTRY_CODE:
        digits = settings.PHONE_COUNTRY_CODE + digits[1:]
    elif settings.PHONE_COUNTRY_CODE and not digits.startswith(settings.PHONE_COUNTRY_CODE) and len(digits) <= 9:
        digits = settings.PHONE_COUNTRY_CODE + digits
    if not 8 <= len(digits) <= 15:
        return ""
    return "+" + digits


def looks_like_phone(value):
    return bool(re.fullmatch(r"[\d\s()+.\-]{6,}", (value or "").strip()))
