"""
The Snippe API (https://docs.snippe.sh): sends money to bank accounts and mobile wallets, and collects
it from mobile wallets.

Everything is set in .env (SNIPPE_...). This file only talks to Snippe; what an answer means for a
request is in payouts.py, and for money in, in finance/collect.py. The API key and signing secret are never logged or shown.

When money is sent there are three outcomes, and mixing them up could pay somebody twice:
  an answer   Snippe took the payout (it is then pending, completed or failed)
  Rejected    Snippe certainly did not take it, so it may be corrected and sent again
  NoAnswer    nobody knows (timeout, server error): look it up before anything else
"""
import hashlib
import hmac
import json
import logging
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from django.conf import settings
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext

log = logging.getLogger("payments.snippe")

MIN_AMOUNT = 5000
WEBHOOK_MAX_AGE = 300  # seconds
PAGE, MAX_PAGES = 100, 10

# Snippe's bank codes, with the names people write for them (compared by plain_name below).
BANKS = {
    "ABSA": "absa, barclays", "ACCESS": "access, accessbank", "AKIBA": "akiba, akiba commercial", "AMANA": "amana",
    "AZANIA": "azania", "BANCABC": "bancabc, abc, african banking corporation", "BARODA": "baroda, bank of baroda",
    "BOA": "boa, bank of africa", "BOI": "boi, bank of india", "CANARA": "canara", "CITI": "citi, citibank",
    "CRDB": "crdb", "DASHENG": "dasheng, china dasheng", "DCB": "dcb, dcb commercial, dar es salaam community",
    "DTB": "dtb, diamond trust", "ECOBANK": "eco, ecobank", "EQUITY": "equity", "EXIM": "exim",
    "FNB": "fnb, first national", "GT BANK": "gt, gtbank, guaranty trust", "HABIB": "habib, habib african",
    "ICB": "icb, international commercial", "IMBANK": "imbank, i&m, im", "KCB": "kcb",
    "KILIMANJARO": "kilimanjaro, kilimanjaro cooperative, kilimanjaro co operative", "MAENDELEO": "maendeleo",
    "MKOMBOZI": "mkombozi, mkombozi commercial", "MWALIMU": "mwalimu, mwalimu commercial",
    "MWANGA": "mwanga, mwanga hakika, mwanga hakika microfinance", "NBC": "nbc, national bank of commerce",
    "NCBA": "ncba", "NMB": "nmb, national microfinance", "PBZ": "pbz, people's bank of zanzibar",
    "SCB": "scb, standard chartered", "SELCOMPESA": "selcompesa, selcom pesa, selcom", "STANBIC": "stanbic",
    "TCB": "tcb, tanzania commercial", "UBA": "uba, united bank for africa", "UCHUMI": "uchumi, uchumi commercial",
    "YETU": "yetu, yetu microfinance",
}


class SnippeError(Exception):
    pass


class Rejected(SnippeError):
    """Snippe did not take it: nothing was sent."""


class Busy(Rejected):
    """Nothing was sent, and nothing is wrong with the payment: try again in a minute."""


class NoAnswer(SnippeError):
    """It is not known whether Snippe took it."""


# ---------------------------------------------------------------- settings
def enabled():
    return bool(settings.SNIPPE_ENABLED)


def is_live():
    return not settings.SNIPPE_API_KEY.startswith("snp_test_")


def problem():
    """Why Snippe cannot be used with the present settings, or ""."""
    key = settings.SNIPPE_API_KEY
    if not enabled():
        return gettext("Snippe is switched off (SNIPPE_ENABLED in .env).")
    if not key:
        return gettext("SNIPPE_API_KEY is missing in .env.")
    if not key.startswith("snp_"):
        return gettext("SNIPPE_API_KEY in .env is not a Snippe key: it starts with snp_test_ or snp_.")
    if not settings.SNIPPE_BASE_URL.startswith("https://"):
        return gettext("SNIPPE_BASE_URL in .env must start with https://.")
    # A sandbox payment must never count as paid on the real system, nor a test copy send real money.
    if settings.PRODUCTION and not is_live():
        return gettext("SNIPPE_API_KEY is a sandbox key, but this is the production system.")
    if not settings.PRODUCTION and is_live():
        return gettext("SNIPPE_API_KEY is a live key, which only works with APP_ENV=production. Use a sandbox key (snp_test_) here.")
    return ""


# ---------------------------------------------------------------- bank names
def plain_name(name):
    words = re.sub(r"[^a-z0-9&' ]+", " ", (name or "").lower()).split()
    return " ".join(w for w in words if w not in ("bank", "plc", "ltd", "limited", "t", "tz", "the"))


_CODES = {plain_name(alias): code for code, names in BANKS.items() for alias in [code, *names.split(",")]}
_CODES.pop("", None)


def bank_code(name):
    """Snippe's code for a bank name ("CRDB Bank" -> "CRDB"), or "". Only exact names: a wrong guess
    would send the money to another bank."""
    plain = plain_name(name)
    return _CODES.get(plain) or _CODES.get(re.sub(r"\s*\btanzania$", "", plain)) or ""


# ---------------------------------------------------------------- calls
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # never carry the key to another address


_opener = urllib.request.build_opener(_NoRedirect)


def _call(method, path, body=None, key=""):
    """The "data" of Snippe's answer; raises Rejected or NoAnswer."""
    headers = {"Authorization": f"Bearer {settings.SNIPPE_API_KEY}", "Accept": "application/json",
               "User-Agent": "company-management/1.0"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if key:
        headers["Idempotency-Key"] = key
    request = urllib.request.Request(settings.SNIPPE_BASE_URL.rstrip("/") + path, data=data, headers=headers, method=method)
    try:
        with _opener.open(request, timeout=settings.SNIPPE_TIMEOUT) as response:
            answer = json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise _refusal(error, method, path) from None
    except urllib.error.URLError as error:
        log.warning("Snippe %s %s: %s", method, path, error.reason)
        if isinstance(error.reason, (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError)):
            raise Busy(gettext("Could not connect to Snippe. Check the internet connection and try again.")) from None
        raise NoAnswer(gettext("Snippe did not answer.")) from None
    except (OSError, ValueError) as error:  # cut off while reading, or not JSON
        log.warning("Snippe %s %s: %s", method, path, type(error).__name__)
        raise NoAnswer(gettext("Snippe did not answer.")) from None
    found = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(found, dict):
        raise NoAnswer(gettext("Snippe's answer could not be read."))
    return found


def _refusal(error, method, path):
    try:
        answer = json.loads(error.read())
        code, message = str(answer.get("error_code") or ""), str(answer.get("message") or "")[:200]
    except (OSError, ValueError, AttributeError):
        code, message = "", ""
    log.warning("Snippe %s %s: HTTP %s %s %s", method, path, error.code, code, message)
    if "insufficient balance" in message.lower():  # sent as a 500, but a clear no
        return Rejected(gettext("There is not enough money in the Snippe account: {0}").format(message))
    if error.code in (401, 403):
        return Rejected(gettext("Snippe refused the API key: {0}").format(message or error.code))
    if error.code == 429:
        return Busy(gettext("Too many requests to Snippe. Wait a minute and try again."))
    if 400 <= error.code < 500 and error.code not in (408, 409):
        return Rejected(gettext("Snippe refused it: {0}").format(message or error.code))
    return NoAnswer(gettext("Snippe had a problem: {0}").format(message or error.code))


def send_payout(payload, key):
    return _call("POST", "/v1/payouts/send", payload, key)


def get_payout(reference):
    return _call("GET", f"/v1/payouts/{quote(reference, safe='')}")


def list_payouts(limit, offset):
    return _call("GET", f"/v1/payouts?limit={int(limit)}&offset={int(offset)}")


def create_payment(payload, key):
    """Ask a customer for money: they get a prompt on their phone."""
    return _call("POST", "/v1/payments", payload, key)


def get_payment(reference):
    return _call("GET", f"/v1/payments/{quote(reference, safe='')}")


def list_payments(limit, offset):
    return _call("GET", f"/v1/payments?limit={int(limit)}&offset={int(offset)}")


def fee(amount):
    """What Snippe charges to send this amount."""
    try:
        return int(_call("GET", f"/v1/payouts/fee?amount={int(amount)}")["fee_amount"])
    except (KeyError, TypeError, ValueError):
        raise NoAnswer(gettext("Snippe's answer could not be read."))


# ---------------------------------------------------------------- reading answers
def value(data, name):
    """data["amount"]["value"] as a Decimal, or None."""
    try:
        return Decimal(str((data.get(name) or {}).get("value")))
    except (AttributeError, InvalidOperation):
        return None


def meta(data, name):
    """What we attached ourselves when asking."""
    metadata = data.get("metadata")
    return str(metadata.get(name) or "") if isinstance(metadata, dict) else ""


def find(lister, name, key, created_at):
    """Look for our key in one of Snippe's lists: (the item or None, whether the search was complete)."""
    oldest = created_at - timedelta(hours=1)
    seen = 0
    for page in range(MAX_PAGES):
        answer = lister(PAGE, page * PAGE)
        items = answer.get("items")
        if not isinstance(items, list):
            raise NoAnswer(gettext("Snippe's answer could not be read."))
        for item in items:
            if isinstance(item, dict) and meta(item, name) == key:
                return item, True
        seen += len(items)
        total = answer.get("total")
        if isinstance(total, int) and seen >= total:
            return None, True
        if not items:
            return None, False
        first, last = (parse_datetime(str(i.get("created_at") or "")) for i in (items[0], items[-1]))
        if first and last and last < first and last < oldest:  # newest first, and older than ours already
            return None, True
    return None, False


# ---------------------------------------------------------------- webhooks
def signed_by_snippe(body, timestamp, signature):
    """The message (raw bytes) was signed with our secret, in the last few minutes."""
    secret = settings.SNIPPE_WEBHOOK_SECRET
    if not (secret and timestamp and signature and timestamp.isascii() and timestamp.isdigit()):
        return False
    if abs(time.time() - int(timestamp)) > WEBHOOK_MAX_AGE:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.strip().lower().encode())
