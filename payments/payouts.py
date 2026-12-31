"""
Sending money through Snippe (the API itself is in snippe.py): for a payment request, or for one receiver of
a payroll payment (what is special about payrolls is in payroll/sending.py).

After the SMS code the request becomes "sending" and Snippe is asked to pay. It is paid, and recorded in
expenses, only when Snippe says the money arrived: by a webhook, by the request page asking, or by
`python manage.py check_payouts`. If Snippe refuses or the payment fails, it goes back to the accountant.

Nobody may be paid twice. So the payout is saved before Snippe is asked; a request has one open payout at
a time and cannot be changed or cancelled meanwhile; and when no answer came, the payout is looked up
at Snippe and, if missing, repeated only with the same key and the same words, which Snippe never pays twice.
"""
import logging
import re
import secrets
import time
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext

from core.notify import notify
from finance.models import Expense

from . import services as flow
from . import snippe
from .models import PaymentRequest, Payout, RequestStep

log = logging.getLogger("payments.snippe")

Status, Action = PaymentRequest.Status, RequestStep.Action
METHODS = ("bank", "mobile")
KEY_LIFE = timedelta(hours=23)  # Snippe remembers a key for 24 hours
PER_MINUTE = 40  # payouts asked about in a minute; Snippe allows 60 calls
META = "payout_key"  # our key, in what Snippe keeps with the payout


class Unpayable(Exception):
    """Snippe cannot pay this account or amount. `field`: the form field to correct, if one."""

    def __init__(self, text, field=None):
        super().__init__(text)
        self.field = field


# ---------------------------------------------------------------- what is asked
def amount_problem(amount, currency):
    if currency != "TZS":
        return gettext("Snippe sends Tanzanian shillings (TZS) only.")
    if amount != int(amount):
        return gettext("Snippe sends whole shillings only, without cents.")
    if amount < snippe.MIN_AMOUNT:
        return gettext("Snippe sends TZS {0:,} or more.").format(snippe.MIN_AMOUNT)
    return ""


def recipient(method, institution, name, number):
    """The account in Snippe's terms, or Unpayable."""
    name = " ".join((name or "").split())
    if not name:
        raise Unpayable(gettext("Whose account is it?"), "account_name")
    if method == "bank":
        code = snippe.bank_code(institution)
        if not code:
            raise Unpayable(gettext("Snippe does not know this bank. Write its usual name, e.g. CRDB Bank, or pay it by hand."), "institution")
        account = re.sub(r"[\s-]", "", number or "")
        if not re.fullmatch(r"[A-Za-z0-9]{5,34}", account):
            raise Unpayable(gettext("Enter a valid bank account number."), "account_number")
        return {"channel": "bank", "recipient_bank": code, "recipient_account": account, "recipient_name": name}
    if method == "mobile":
        if "tpesa" in re.sub(r"[^a-z]", "", (institution or "").lower()):
            raise Unpayable(gettext("Snippe does not send to T-Pesa. Pay it by hand."), "institution")
        phone = re.sub(r"\D", "", number or "")
        if not re.fullmatch(r"255[67]\d{8}", phone):
            raise Unpayable(gettext("Enter a Tanzanian mobile number, e.g. 0712 345 678."), "account_number")
        return {"channel": "mobile", "recipient_phone": phone, "recipient_name": name}
    raise Unpayable(gettext("Snippe sends to bank accounts and mobile money only."), "method")


def payload_for(req, key):
    return payload(req.amount, req.currency, f"Payment {req.number}", {META: key, "request": req.number},
                   recipient(req.payment_method, req.pay_institution, req.pay_account_name, req.pay_account_number))


def payload(amount, currency, narration, metadata, account):
    problem = amount_problem(amount, currency)
    if problem:
        raise Unpayable(problem)
    asked = {"amount": int(amount), "narration": narration, "metadata": metadata, **account}
    if settings.SNIPPE_WEBHOOK_URL.startswith("https://"):
        asked["webhook_url"] = settings.SNIPPE_WEBHOOK_URL
    return asked


def ensure_possible(req):
    """Everything that can be known before the SMS code is used up."""
    problem = snippe.problem()
    if problem:
        raise flow.NotAllowed(gettext("{0} To record a payment made by hand, open Correct details and untick Snippe.").format(problem))
    try:
        payload_for(req, "check")
    except Unpayable as error:
        raise flow.NotAllowed(str(error))


def fee_note(req):
    """"Snippe charges TZS 1,500, so ..." for the accountant, or "" when Snippe does not say."""
    try:
        ensure_possible(req)
        fee = snippe.fee(req.amount)
    except (snippe.SnippeError, flow.NotAllowed):
        return ""
    return gettext("Snippe charges {0} {1:,}: {0} {2:,} will leave the Snippe account.").format(req.currency, fee, int(req.amount) + fee)


# ---------------------------------------------------------------- sending
def send(req, user, checked, note=""):
    """Called by services.release once the SMS code is right. `checked`: the fingerprint it was right for."""
    key = f"dkz{req.pk}-{secrets.token_hex(7)}"
    with transaction.atomic():
        req = PaymentRequest.objects.select_for_update().get(pk=req.pk)
        if req.status == Status.READY and flow.fingerprint(req) != checked:
            raise flow.NotAllowed(gettext("The payment details have just changed. Check them and ask for a new code."))
        # The change of status is the lock: of two people paying at once, one finds nothing to change.
        taken = PaymentRequest.objects.filter(pk=req.pk, status=Status.READY).update(
            status=Status.SENDING, holder=user, updated_at=timezone.now())
        if not taken:
            raise flow.NotAllowed(gettext("This request has already been dealt with."))
        payout = Payout.objects.create(request=req, key=key, live=snippe.is_live(), amount=req.amount,
                                       payload=payload_for(req, key), sent_by=user, note=note)
        RequestStep.objects.create(request=req, action=Action.SENT, author=user, note=note)
        req.participants.add(user)
    # Saved first, asked second: if the server stops here, the payout is still known.
    _ask(payout, first=True)
    payout.refresh_from_db()
    return payout


def _ask(payout, first):
    try:
        answer = snippe.send_payout(payout.payload, payout.key)
    except snippe.Rejected as error:
        if first and payout.line_id and isinstance(error, snippe.Busy):  # surely not sent: it keeps its place
            _seen(payout, status=Payout.Status.QUEUED, problem=str(error))
            return
        if first:
            fail(payout, str(error))
        else:  # the first try may still have gone through
            _seen(payout, problem=str(error))
    except snippe.NoAnswer as error:
        _seen(payout, problem=str(error))
    else:
        apply(payout, answer)


def _seen(payout, **changes):
    if "problem" in changes:
        changes["problem"] = changes["problem"][:255]
    Payout.objects.filter(pk=payout.pk).update(checked_at=timezone.now(), **changes)


# ---------------------------------------------------------------- many at once (payrolls)
def _room():
    """Whether Snippe may be called again now."""
    return Payout.objects.filter(checked_at__gt=timezone.now() - timedelta(minutes=1)).count() < PER_MINUTE


def _launch(payout):
    """Ask Snippe for a queued payout. Of two people here at once, one finds nothing to change."""
    now = timezone.now()
    if Payout.objects.filter(pk=payout.pk, status=Payout.Status.QUEUED).update(
            status=Payout.Status.UNKNOWN, created_at=now, checked_at=now, problem=""):
        payout.refresh_from_db()
        _ask(payout, first=True)
    payout.refresh_from_db()


def send_queued(seconds=8):
    """Send the next payouts of the queue, as many as the time and Snippe's limit allow. The rest follow when
    the payment's page asks again, or `manage.py check_payouts` runs."""
    if snippe.problem():
        return
    stop = time.monotonic() + seconds
    waiting = Payout.objects.filter(status=Payout.Status.QUEUED, live=snippe.is_live()).order_by("pk")
    for payout in list(waiting[:PER_MINUTE]):
        if time.monotonic() > stop or not _room():
            return
        _launch(payout)
        if payout.status in (Payout.Status.QUEUED, Payout.Status.UNKNOWN):
            return  # Snippe is busy or silent: leave it alone for now


def check_some(found, resend=False, limit=5):
    """Ask about a few of these payouts, those not asked about for longest."""
    sent = found.filter(status__in=[Payout.Status.UNKNOWN, Payout.Status.PENDING])
    pause = 4 if resend else 20 if sent.count() <= 15 else 60
    due = sent.filter(checked_at__lt=timezone.now() - timedelta(seconds=pause)).order_by("checked_at")
    for payout in list(due[:limit]):
        if _room():
            check(payout, resend=resend)


# ---------------------------------------------------------------- finding out
def check(payout, resend=False):
    """Ask Snippe how it went. `resend`: if Snippe has no record of it, ask again with the same key.
    Raises SnippeError when Snippe cannot be asked."""
    if payout.status == Payout.Status.FAILED or payout.status == Payout.Status.REVERSED:
        return payout
    problem = snippe.problem()
    if problem:
        raise snippe.SnippeError(problem)
    if payout.live != snippe.is_live():
        raise snippe.SnippeError(gettext("This payment was sent with another kind of Snippe key (sandbox or live)."))
    if payout.status == Payout.Status.QUEUED:
        _launch(payout)
    elif payout.reference:
        apply(payout, snippe.get_payout(payout.reference))
    else:
        found, certain = snippe.find(snippe.list_payouts, META, payout.key, payout.created_at)
        if found:
            apply(payout, found)
        elif timezone.now() - payout.created_at < KEY_LIFE:
            if resend:
                _ask(payout, first=False)
            else:
                _seen(payout)
        elif certain:
            fail(payout, gettext("Snippe has no record of this payment: nothing was sent."))
        else:
            _seen(payout)
    payout.refresh_from_db()
    return payout


def check_open(resend=False):
    """The payouts still open, as many as Snippe's limit allows; for `manage.py check_payouts`. [(payout, error)]"""
    out = []
    send_queued(seconds=30)
    asked = Payout.objects.filter(status__in=[Payout.Status.UNKNOWN, Payout.Status.PENDING])
    for payout in list(asked.select_related("request", "line__payment__payroll", "sent_by")
                       .order_by(F("checked_at").asc(nulls_first=True), "pk")):
        if not _room():
            break
        try:
            out.append((check(payout, resend=resend), ""))
        except snippe.SnippeError as error:
            out.append((payout, str(error)))
    return out


def receive(event):
    """A webhook whose signature is right. True when it was about one of our payouts."""
    data = event.get("data")
    if not isinstance(data, dict) or not str(event.get("type") or "").startswith("payout."):
        return False
    reference = str(data.get("reference") or "")
    payout = Payout.objects.filter(reference=reference).first() if reference else None
    if payout is None and snippe.meta(data, META):  # it can arrive before the answer to our own call
        payout = Payout.objects.filter(key=snippe.meta(data, META), reference="").first()
    if payout is None or event.get("livemode") is not payout.live:
        return False
    apply(payout, data)
    return True


# ---------------------------------------------------------------- what an answer changes
def apply(payout, data):
    """Record what Snippe says about this payout. Safe to repeat, and in any order."""
    reference = str(data.get("reference") or "")[:80]
    amount = snippe.value(data, "amount")
    if not reference or (payout.reference and payout.reference != reference) or (amount is not None and amount != payout.amount):
        log.error("Snippe's answer does not match payout %s", payout.key)
        _seen(payout, problem=gettext("Snippe's answer does not match this payment. Check it in the Snippe dashboard."))
        return
    changes = {"reference": reference, "problem": ""}
    if data.get("external_reference"):
        changes["external_reference"] = str(data["external_reference"])[:80]
    fee = snippe.value(data, "fees")
    if fee is None and isinstance(data.get("settlement"), dict):  # in webhooks
        fee = snippe.value(data["settlement"], "fees")
    if fee is not None and fee >= 0:
        changes["fee"] = fee
    status = data.get("status")
    if status in ("failed", "reversed"):
        changes.pop("problem")
    _seen(payout, **changes)
    payout.refresh_from_db()
    if status == "completed":
        complete(payout)
    elif status == "failed":
        fail(payout, str(data.get("failure_reason") or gettext("The bank or network did not accept it.")))
    elif status == "reversed":
        reverse(payout, str(data.get("failure_reason") or ""))
    else:
        Payout.objects.filter(pk=payout.pk, status=Payout.Status.UNKNOWN).update(status=Payout.Status.PENDING)


def _move(payout, sources, status, **changes):
    """Change the status once: False when somebody else (a webhook, another page) already did."""
    moved = Payout.objects.filter(pk=payout.pk, status__in=sources).update(
        status=status, finished_at=timezone.now(), checked_at=timezone.now(), **changes)
    payout.refresh_from_db()
    return bool(moved)


def _tell_officers(payout, text):
    req = payout.request
    notify([payout.sent_by, req.prepared_by, *flow.payment_officers()], text, flow._url(req), None, icon="alert", tone="rose")


def _paid(req, payout):
    """Record the request as paid by this payout, and Snippe's fee."""
    flow.record_paid(req, payout.sent_by, payout.note, payout=payout)
    if payout.fee:
        Expense.objects.create(
            date=timezone.localdate(), category=Expense.Category.OTHER, source=Expense.Source.REQUEST,
            title=f"{'' if payout.live else '[TEST] '}Snippe fee · {req.number}", payee="Snippe", amount=payout.fee,
            payment_request=req, notes=f"Snippe {payout.reference}", created_by=payout.sent_by)


def complete(payout):
    """The money arrived: the request is paid."""
    with transaction.atomic():
        late = payout.status == Payout.Status.FAILED
        if not _move(payout, [*Payout.OPEN, Payout.Status.FAILED], Payout.Status.COMPLETED, problem=""):
            return
        if payout.line_id:
            from payroll import sending
            sending.arrived(payout, late)
            return
        req = PaymentRequest.objects.select_for_update().get(pk=payout.request_id)
        others = req.payouts.exclude(pk=payout.pk).filter(status__in=[*Payout.OPEN, Payout.Status.COMPLETED]).exists()
        expected = req.status == (Status.READY if late else Status.SENDING)
        if others or not expected:
            _tell_officers(payout, f"Check {req.number}: Snippe now says an earlier payment of {flow._money(req)} did arrive, "
                                   "after it was reported as failed. It may have been paid twice.")
        if expected:
            _paid(req, payout)


def fail(payout, reason):
    """The money did not go: back to the accountant, who may correct it and pay again."""
    reason = reason.strip()[:255]
    with transaction.atomic():
        if not _move(payout, Payout.OPEN, Payout.Status.FAILED, problem=reason):
            return
        if payout.line_id:
            from payroll import sending
            sending.did_not_arrive(payout, reason)
            return
        req = payout.request
        earlier = req.payouts.filter(status=Payout.Status.COMPLETED).first()
        if earlier and PaymentRequest.objects.filter(pk=req.pk, status=Status.SENDING).exists():
            _paid(PaymentRequest.objects.get(pk=req.pk), earlier)  # an earlier try did arrive after all
            return
        PaymentRequest.objects.filter(pk=req.pk, status=Status.SENDING).update(status=Status.READY, updated_at=timezone.now())
        RequestStep.objects.create(request=req, action=Action.FAILED, author=payout.sent_by, note=reason)
        notify([payout.sent_by, req.prepared_by],
               f"{req.number} was not paid: {reason} Check the details and pay it again.", flow._url(req), None,
               icon="alert", tone="rose")


def reverse(payout, reason):
    """The bank or network sent the money back after it had arrived: the request is unpaid again."""
    if payout.is_open:  # we never heard that it had arrived
        fail(payout, reason or gettext("The money was sent back."))
        return
    with transaction.atomic():
        if not _move(payout, [Payout.Status.COMPLETED], Payout.Status.REVERSED, problem=reason[:255]):
            return
        if payout.line_id:
            from payroll import sending
            sending.came_back(payout, reason)
            return
        req = PaymentRequest.objects.select_for_update().get(pk=payout.request_id)
        back = req.status == Status.PAID and not req.payouts.filter(status=Payout.Status.COMPLETED).exists()
        if back:
            # The fee was still charged, so its expense stays.
            req.expenses.exclude(payee="Snippe", title__contains="Snippe fee").delete()
            req.status, req.paid_by, req.paid_on, req.holder = Status.READY, None, None, payout.sent_by
            req.save(update_fields=["status", "paid_by", "paid_on", "holder", "updated_at"])
        RequestStep.objects.create(request=req, action=Action.FAILED, author=payout.sent_by,
                                   note=(gettext("The money was sent back.") + " " + reason).strip())
        _tell_officers(payout, f"The money of {req.number} ({flow._money(req)}) was sent back to the Snippe account. "
                               + ("The request is unpaid again." if back else "Check the request."))
