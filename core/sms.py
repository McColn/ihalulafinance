"""
Text messages (SMS). Every SMS the system sends goes through send_sms().

SMS_PROVIDER in .env (SMS_BACKEND in the settings) decides what happens to it:
  console  print it in the terminal running the server (default; nothing is sent)
  none     payments need no code at all (see codes_on)
  locmem   keep it in core.sms.outbox (used by the tests)

To send real messages, add a backend here that calls your SMS gateway
(e.g. Beem, NextSMS, Africa's Talking) and select it in .env.
"""
import logging

from django.conf import settings

log = logging.getLogger("core.sms")

outbox = []  # messages sent with the locmem backend: [{"to": ..., "text": ...}]


class SmsError(Exception):
    pass


def backend():
    return getattr(settings, "SMS_BACKEND", "console")


def codes_on():
    """False when payments are confirmed without a code."""
    return backend() not in ("none", "off", "no", "false", "0")


def delivers_for_real():
    """False while messages only go to the console or memory: then a person without a phone
    number can still be given a code to read from the console."""
    return codes_on() and backend() not in ("console", "locmem")


def send_sms(to, text):
    name = backend()
    if name == "locmem":
        outbox.append({"to": to, "text": text})
    elif name == "console":
        line = "-" * 64
        print(f"\n{line}\nSMS to {to or '(no phone number)'}\n{text}\n{line}\n", flush=True)
        log.info("SMS to %s written to the console", to or "(no phone number)")
    else:
        raise SmsError(f"The SMS provider “{name}” is not connected yet. Set SMS_PROVIDER=console or none in .env.")
