"""
Collecting money from a customer's phone through Snippe (the API itself is in payments/snippe.py).

The customer gets a prompt on their phone and types their PIN. Nothing is recorded until Snippe says they
paid: by a webhook, by the page asking, or by `python manage.py check_payouts`. It is then recorded in
money in once, with Snippe's fee as an expense.

A network sometimes confirms late, so a payment first reported as failed or expired can still turn out paid.
"""
import logging
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext

from core.notify import notify
from payments import snippe

from .models import Collection, Expense, Income

log = logging.getLogger("payments.snippe")

Status = Collection.Status
MIN_AMOUNT = 500
META = "collection_key"  # our key, in what Snippe keeps with the payment
SAME = timedelta(seconds=90)  # Snippe takes the same number and amount within this time as one payment
EXPIRY = timedelta(minutes=15)  # the prompt works for 10 minutes
LATE = timedelta(hours=2)  # how long check_open keeps asking about unpaid ones


def plain_phone(number):
    """"255712345678", as Snippe wants it, or "" if it is not a Tanzanian mobile number."""
    from employees.phone import normalize_phone
    digits = normalize_phone(number).lstrip("+")
    return digits if re.fullmatch(r"255[67]\d{8}", digits) else ""


# ---------------------------------------------------------------- asking
def payload(item):
    first, _, last = " ".join(item.customer.split()).partition(" ")
    customer = {"firstname": first, "lastname": last or first}  # both are required
    if item.email:
        customer["email"] = item.email
    asked = {"payment_type": "mobile", "details": {"amount": int(item.amount), "currency": "TZS"},
             "phone_number": item.phone, "customer": customer, "metadata": {META: item.key}}
    if settings.SNIPPE_WEBHOOK_URL.startswith("https://"):
        asked["webhook_url"] = settings.SNIPPE_WEBHOOK_URL
    return asked


def start(item, user):
    """Save the collection and send the prompt. Returns the one already waiting if this is a double click."""
    twin = Collection.objects.filter(phone=item.phone, amount=item.amount, status__in=Collection.OPEN,
                                     created_at__gt=timezone.now() - SAME).first()
    if twin:
        return twin
    item.key, item.live, item.created_by = f"in-{secrets.token_hex(12)}", snippe.is_live(), user
    item.save()  # saved first, asked second: if the server stops here it is still known
    try:
        answer = snippe.create_payment(payload(item), item.key)
    except snippe.Rejected as error:
        _close(item, Status.FAILED, str(error))
    except snippe.NoAnswer as error:
        _seen(item, problem=str(error))
    else:
        apply(item, answer)
    item.refresh_from_db()
    return item


def _seen(item, **changes):
    if "problem" in changes:
        changes["problem"] = changes["problem"][:255]
    Collection.objects.filter(pk=item.pk).update(checked_at=timezone.now(), **changes)


# ---------------------------------------------------------------- finding out
def check(item):
    """Ask Snippe how it went. Raises SnippeError when Snippe cannot be asked."""
    problem = snippe.problem()
    if problem:
        raise snippe.SnippeError(problem)
    if item.live != snippe.is_live():
        raise snippe.SnippeError(gettext("This payment was sent with another kind of Snippe key (sandbox or live)."))
    if item.reference:
        answer = snippe.get_payment(item.reference)
        if answer.get("status") == "completed" and _fee(answer) is None:
            answer = _with_fee(item, answer)
        apply(item, answer)
    else:
        found, certain = snippe.find(snippe.list_payments, META, item.key, item.created_at)
        if found:
            apply(item, found)
        elif certain and timezone.now() - item.created_at > EXPIRY:
            _close(item, Status.FAILED, gettext("Snippe has no record of this payment: the customer was not asked."))
        else:
            _seen(item)
    item.refresh_from_db()
    return item


def _with_fee(item, answer):
    """One payment is answered without its fee; the list has it."""
    try:
        found, _ = snippe.find(snippe.list_payments, META, item.key, item.created_at)
    except snippe.SnippeError:
        return answer
    return {**answer, "settlement": found.get("settlement")} if found else answer


def check_open():
    """Those still waiting, and those that lately were not paid (a network may confirm late). [(item, error)]"""
    recent = timezone.now() - LATE
    items = Collection.objects.filter(status__in=Collection.OPEN) | Collection.objects.filter(
        status__in=[Status.FAILED, Status.CANCELLED], created_at__gt=recent).exclude(reference="")
    out = []
    for item in items:
        try:
            out.append((check(item), ""))
        except snippe.SnippeError as error:
            out.append((item, str(error)))
    return out


def receive(event):
    """A webhook whose signature is right. True when it was about one of our collections."""
    data = event.get("data")
    if not isinstance(data, dict) or not str(event.get("type") or "").startswith("payment."):
        return False
    reference = str(data.get("reference") or "")
    item = Collection.objects.filter(reference=reference).first() if reference else None
    if item is None and snippe.meta(data, META):  # it can arrive before the answer to our own call
        item = Collection.objects.filter(key=snippe.meta(data, META), reference="").first()
    if item is None or event.get("livemode") is not item.live:
        return False
    apply(item, data)
    return True


# ---------------------------------------------------------------- what an answer changes
def _fee(data):
    settlement = data.get("settlement")
    fee = snippe.value(settlement, "fees") if isinstance(settlement, dict) else None
    return fee if fee is not None and fee >= 0 else None


def apply(item, data):
    """Record what Snippe says about this payment. Safe to repeat, and in any order."""
    reference = str(data.get("reference") or "")[:80]
    amount = snippe.value(data, "amount")
    if reference and Collection.objects.filter(reference=reference).exclude(pk=item.pk).exists():
        # Snippe answered with an earlier payment: one payment must not be recorded twice.
        _close(item, Status.FAILED, gettext("This customer was just asked for the same amount: see the earlier one."))
        return
    if not reference or (item.reference and item.reference != reference) or (amount is not None and amount != item.amount):
        log.error("Snippe's answer does not match collection %s", item.key)
        _seen(item, problem=gettext("Snippe's answer does not match this payment. Check it in the Snippe dashboard."))
        return
    changes, fee, status = {"reference": reference}, _fee(data), data.get("status")
    if data.get("external_reference"):
        changes["external_reference"] = str(data["external_reference"])[:80]
    if fee is not None:
        changes["fee"] = fee
    _seen(item, **changes)
    item.refresh_from_db()
    if status == "completed":
        complete(item)
    elif status in ("failed", "cancelled", "expired"):
        reason = str(data.get("failure_reason") or "") or (
            gettext("The customer did not complete the payment.") if status == "failed" else
            gettext("The customer did not answer in time, or cancelled."))
        _close(item, Status.FAILED if status == "failed" else Status.CANCELLED, reason)
    elif status == "reversed":
        reverse_payment(item, str(data.get("failure_reason") or ""))
    else:
        Collection.objects.filter(pk=item.pk, status=Status.UNKNOWN).update(status=Status.PENDING, problem="")


def _move(item, sources, status, **changes):
    """Change the status once: False when somebody else (a webhook, another page) already did."""
    moved = Collection.objects.filter(pk=item.pk, status__in=sources).update(
        status=status, finished_at=timezone.now(), checked_at=timezone.now(), **changes)
    item.refresh_from_db()
    return bool(moved)


def _tell(item, text, icon, tone):
    test = "" if item.live else "[TEST] "
    notify([item.created_by], test + text, reverse("income_collection", args=[item.pk]), None, icon=icon, tone=tone)


def _close(item, status, reason):
    """Not paid. The money can be asked for again as a new collection."""
    with transaction.atomic():
        if _move(item, Collection.OPEN, status, problem=reason[:255]):
            _tell(item, f"{item.customer} did not pay TZS {item.amount:,.0f}: {reason}", "alert", "rose")


def complete(item):
    """The customer paid: record it in money in."""
    test = "" if item.live else "[TEST] "  # sandbox: no real money moved
    with transaction.atomic():
        if _move(item, [*Collection.OPEN, Status.FAILED, Status.CANCELLED], Status.COMPLETED, problem=""):
            item.income = Income.objects.create(
                date=timezone.localdate(), category=item.category, title=test + item.title, received_from=item.customer,
                amount=item.amount, method=Income.Method.MOBILE, account="Snippe", reference=item.reference,
                notes=f"Collected with Snippe from +{item.phone}", created_by=item.created_by)
            item.save(update_fields=["income"])
            _tell(item, f"{item.customer} paid TZS {item.amount:,.0f}: “{item.title}”. It is recorded in money in.", "banknote", "green")
        # The fee can be told later than the payment.
        item = Collection.objects.select_for_update().get(pk=item.pk)
        if item.status == Status.COMPLETED and item.fee and item.fee_expense_id is None and item.income_id:
            item.fee_expense = Expense.objects.create(
                date=timezone.localdate(), category=Expense.Category.OTHER, source=Expense.Source.GENERAL,
                title=f"{test}Snippe fee · {item.title}", payee="Snippe", amount=item.fee,
                notes=f"Snippe {item.reference}", created_by=item.created_by)
            item.save(update_fields=["fee_expense"])


def reverse_payment(item, reason):
    """The network took the money back after it was paid: it is no longer money in."""
    if item.is_open:  # we never heard that it was paid
        _close(item, Status.FAILED, reason or gettext("The money was taken back."))
        return
    with transaction.atomic():
        if not _move(item, [Status.COMPLETED], Status.REVERSED, problem=(reason or gettext("The money was taken back."))[:255]):
            return
        if item.income:
            item.income.delete()
        _tell(item, f"The network took back TZS {item.amount:,.0f} paid by {item.customer} (“{item.title}”). "
                    "It was removed from money in.", "alert", "rose")
