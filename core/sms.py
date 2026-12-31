"""
Text messages (SMS). Every SMS the system sends goes through send_sms().

SMS_BACKEND in .env decides what happens to it:
  console  print it in the terminal running the server (default; nothing is sent)
  beem     send it with Beem Africa (https://docs.beem.africa/api-reference/send-sms);
           needs SMS_API_KEY, SMS_API_SECRET and SMS_SENDER_ID
  locmem   keep it in core.sms.outbox (used by the tests)

To use another gateway (e.g. NextSMS, Africa's Talking), add it to send_sms() and
select it in .env. Try the settings with `manage.py send_test_sms 0712345678`.
"""
import base64
import json
import logging
import unicodedata
import urllib.error
import urllib.request

from django.conf import settings

log = logging.getLogger("core.sms")

outbox = []  # messages sent with the locmem backend: [{"to": ..., "text": ...}]


class SmsError(Exception):
    pass


def backend():
    return getattr(settings, "SMS_BACKEND", "console")


def delivers_for_real():
    """False while messages only go to the console or memory: then a person without a phone
    number can still be given a code to read from the console."""
    return backend() not in ("console", "locmem")


BEEM_URL = "https://apisms.beem.africa/v1/send"
TIMEOUT = 10  # seconds; the person is waiting for the page


def _plain(text):
    """Ordinary letters only: curly quotes, long dashes and accents make an SMS dearer or refused."""
    for old, new in (("\u2018", "'"), ("\u2019", "'"), ("\u201c", '"'), ("\u201d", '"'), ("\u2013", "-"), ("\u2014", "-"),
                     ("\u2026", "...")):
        text = text.replace(old, new)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _beem(to, text):
    missing = [k for k in ("SMS_API_KEY", "SMS_API_SECRET", "SMS_SENDER_ID") if not getattr(settings, k, "")]
    if missing:
        raise SmsError(f"{', '.join(missing)} missing in .env.")
    login = base64.b64encode(f"{settings.SMS_API_KEY}:{settings.SMS_API_SECRET}".encode()).decode()
    body = {"source_addr": settings.SMS_SENDER_ID, "schedule_time": "", "encoding": 0, "message": _plain(text),
            "recipients": [{"recipient_id": 1, "dest_addr": to.lstrip("+")}]}
    request = urllib.request.Request(BEEM_URL, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Basic {login}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:  # a refusal also comes with a reason
        raw = error.read()
    except (OSError, ValueError) as error:
        raise SmsError(f"Beem could not be reached ({type(error).__name__}).")
    try:
        answer = json.loads(raw)
        code = answer.get("code")
        if code == 100 and answer.get("successful", True) and answer.get("valid", 1):
            log.info("SMS accepted by Beem, request %s", answer.get("request_id"))
            return
        reason = answer.get("message") or answer.get("error") or "no reason given"
    except (ValueError, AttributeError):
        raise SmsError("Beem gave an answer that could not be read.")
    raise SmsError(f"Beem refused the message: {str(reason)[:150]} (code {code}).")


def send_sms(to, text):
    name = backend()
    if name == "locmem":
        outbox.append({"to": to, "text": text})
    elif name == "console":
        line = "-" * 64
        print(f"\n{line}\nSMS to {to or '(no phone number)'}\n{text}\n{line}\n", flush=True)
        log.info("SMS to %s written to the console", to or "(no phone number)")
    elif name == "beem":
        if not to:
            raise SmsError("There is no phone number to send to.")
        _beem(to, text)
    else:
        raise SmsError(f"Unknown SMS_BACKEND '{name}'. Use 'console', 'beem' or add a gateway in core/sms.py.")
