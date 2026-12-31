"""
Sending payroll payments with Snippe: one payout per receiver (payments/payouts.py does the sending).

When the director releases a payment, its Snippe lines join a queue: Snippe takes 60 calls a minute, so they go
in small batches while the payment's page is open, or by `manage.py check_payouts`. A line is paid when Snippe
says the money arrived. Lines it could not pay go back to the accountant by themselves, to be corrected and
released again with a new code; the lines already paid stay locked, so nobody is paid twice.
"""
import secrets
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch
from django.utils.translation import gettext

from core.notify import notify
from payments import payouts, snippe
from payments.models import Payout

from . import disbursement as flow
from .models import PaymentAction, PaymentLine, PayrollPayment

State = PaymentLine.State


def whole(amount):
    """Snippe sends whole shillings: a salary's cents are rounded."""
    return amount.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def payload_for(line, payment, key):
    payroll = payment.payroll
    words = f"Salary {payroll.label}" if payment.is_net else f"{payment.title} {payroll.label}"
    if line.reference:
        words += f" ref {line.reference}"
    return payouts.payload(whole(line.amount), payroll.currency, words, {payouts.META: key, "payment": payment.number},
                           payouts.recipient(line.method, line.institution, line.account_name or line.name,
                                             line.account_number))


def problem(line, payment):
    """Why Snippe cannot pay this line, or ""."""
    try:
        payload_for(line, payment, "check")
    except payouts.Unpayable as error:
        return str(error)
    return ""


def queue(line, payment, user, note):
    """Called inside the release: the payout is saved first, and asked of Snippe afterwards."""
    key = f"pay{line.pk}-{secrets.token_hex(7)}"
    Payout.objects.create(line=line, key=key, status=Payout.Status.QUEUED, live=snippe.is_live(),
                          amount=whole(line.amount), payload=payload_for(line, payment, key), sent_by=user, note=note)


def payouts_of(payment):
    return Payout.objects.filter(line__payment=payment)


def lines_with_payouts(payment):
    return payment.lines.select_related("entry").prefetch_related(Prefetch("payouts", Payout.objects.order_by("-pk")))


def advance(payment, resend=False):
    """Send more of the queue and ask how some of this payment's payouts are doing."""
    payouts.send_queued()
    payouts.check_some(payouts_of(payment), resend=resend)


def stop(payment, user):
    """Take back what has not been sent to Snippe yet. Returns how many."""
    if not (user.has_perm(flow.INITIATE_PERM) or user.has_perm(flow.APPROVE_PERM)):
        raise flow.NotAllowed(gettext("You cannot stop this payment."))
    reason, stopped = gettext("Stopped before it was sent."), 0
    for payout in payouts_of(payment).filter(status=Payout.Status.QUEUED):
        with transaction.atomic():
            if payouts._move(payout, [Payout.Status.QUEUED], Payout.Status.FAILED, problem=reason):
                did_not_arrive(payout, reason)
                stopped += 1
    return stopped


# ---------------------------------------------------------------- what Snippe's answers change
# Called by payouts.py, in its transaction, once for each change of a payout.
def _change(payout, before, after):
    return bool(PaymentLine.objects.filter(pk=payout.line_id, state=before).update(state=after))


def _payment(payout):
    return PayrollPayment.objects.select_for_update().select_related("payroll").get(lines=payout.line_id)


def arrived(payout, late):
    payment = _payment(payout)
    line = payout.line
    others = line.payouts.exclude(pk=payout.pk).filter(status__in=[*Payout.OPEN, Payout.Status.COMPLETED]).exists()
    changed = _change(payout, State.UNPAID if late else State.SENDING, State.PAID)
    if others or not changed:
        _alert(payment, payout, f"Check {payment.number}: Snippe now says an earlier payment to {line.name} did arrive, "
                                "after it was reported as failed. They may have been paid twice.")
    if changed:
        line.refresh_from_db()
        flow.tell_employees(payment, [line], None, test=not payout.live)
    settle(payment, payout.sent_by)


def did_not_arrive(payout, reason):
    payment = _payment(payout)
    # An earlier try may have arrived after all, while this one was on its way.
    earlier = payout.line.payouts.filter(status=Payout.Status.COMPLETED).exists()
    _change(payout, State.SENDING, State.PAID if earlier else State.UNPAID)
    settle(payment, payout.sent_by)


def came_back(payout, reason):
    payment = _payment(payout)
    back = not payout.line.payouts.filter(status=Payout.Status.COMPLETED).exists() and _change(payout, State.PAID, State.UNPAID)
    _alert(payment, payout, f"The money sent to {payout.line.name} for {payment.number} was sent back to the Snippe account. "
                            + ("They are unpaid again." if back else "Check the payment."))
    settle(payment, payout.sent_by, reopen=back)


def _alert(payment, payout, text):
    notify([payout.sent_by, *flow.people_with(flow.INITIATE_PERM)], text, payment.get_absolute_url(), None,
           icon="alert", tone="rose")


def settle(payment, user, reopen=False):
    """Bring the payment and its expenses in line with its receivers. `reopen`: one of them is unpaid again."""
    Status, Kind = PayrollPayment.Status, PaymentAction.Kind
    lines = list(payment.lines.all())
    unpaid = [l for l in lines if l.state == State.UNPAID]
    before = payment.status
    payment.paid_amount = sum((l.amount for l in lines if l.state == State.PAID), Decimal(0))
    if any(l.state == State.SENDING for l in lines):
        payment.status = Status.SENDING
    elif not unpaid:
        payment.status = Status.PAID
    elif reopen or before == Status.SENDING:
        payment.status, payment.initiated_by, payment.initiated_at = Status.WAITING, None, None
    payment.save(update_fields=["paid_amount", "status", "initiated_by", "initiated_at"])
    flow.sync_expenses(payment, user)
    if payment.status == before:
        return
    title, currency, url = f"{payment.title} · {payment.payroll.label}", payment.payroll.currency, payment.get_absolute_url()
    if payment.status == Status.PAID:
        PaymentAction.objects.create(payment=payment, kind=Kind.ARRIVED, by=None)
        notify([payment.approved_by, payment.initiated_by], f"{title}: all the money arrived ({currency} {payment.amount:,.0f}).",
               url, None, icon="check", tone="green")
    elif payment.status == Status.WAITING:
        names = ", ".join(l.name for l in unpaid[:5]) + (f" and {len(unpaid) - 5} more" if len(unpaid) > 5 else "")
        PaymentAction.objects.create(payment=payment, kind=Kind.FAILED, by=None, note=f"Not paid: {names}.")
        notify([payment.approved_by, *flow.people_with(flow.INITIATE_PERM)],
               f"{title}: {len(unpaid)} of {len(lines)} receivers not paid ({currency} {payment.due:,.0f}): {names}. "
               "Correct the accounts and send it for approval again.", url, None, icon="alert", tone="rose")
