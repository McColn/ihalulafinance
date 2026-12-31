"""
The payment request (dokezo) workflow: who may see and act, each step, and the
notifications it sends.

Requests climb the leadership ranks one step at a time (see employees.ranks):
staff -> supervisor -> head of their own department -> director. Whoever holds
a request may only send it to the next rank up, so no step can be skipped.
A Director (or Ag. Director) approves it, tagging someone with the "Payment
initiation" permission (an accountant), who may pass it to a fellow officer.
The accountant enters how and where the money goes, receives a one-time SMS code and
completes the payment with it: it is paid and recorded as an expense. The amount is
the one the Director approved; nobody can change it. The Director does not act again,
but is told what was paid and to which account. Anyone involved may cancel it while
it is open. If Snippe sends the money (payouts.py), the code sends it, and the request is
paid once Snippe says it arrived; it cannot be changed or cancelled in between.

An acting leader (Ag. / Kaimu) stands in for an away leader: they are offered in
the leader's place and may act on whatever waits on the leader's desk.
"""
import hashlib

from django.conf import settings
from django.contrib.auth.models import Permission
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core import tokens
from core.notify import notify
from employees import ranks
from employees.models import Employee
from finance.models import Expense

from .models import PaymentRequest, RequestStep
from django.utils.translation import gettext

Status, Action = PaymentRequest.Status, RequestStep.Action


class NotAllowed(Exception):
    pass


class OverBudget(NotAllowed):
    """The request does not fit in what is left on its budget item."""


# ---------------------------------------------------------------- who may do what
PAY_PERM = "payments.process_payment"
PAYABLE = [Status.APPROVED, Status.READY, Status.SENDING, Status.PAID]


def payment_officers(exclude=None):
    """Active employees who may initiate payments: through a role, directly, or as superuser."""
    perm = Permission.objects.filter(content_type__app_label="payments", codename="process_payment").first()
    query = Q(is_superuser=True)
    if perm:
        query |= Q(groups__permissions=perm) | Q(user_permissions=perm)
    qs = Employee.objects.filter(query, is_active=True).distinct().select_related("department")
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return qs.order_by("first_name", "last_name")


def visible_to(user):
    """Requests a user may open: the ones they took part in or that wait on a desk they
    cover as Ag., those charged to the budget of a department they head (to read only), approved
    and paid ones for payment officers, or all with the view-all right."""
    qs = PaymentRequest.objects.all()
    if user.has_perm("payments.view_all_requests"):
        return qs
    cond = (Q(participants=user) | Q(holder_id__in=ranks.desk_ids(user))
            | Q(budget_line__department__head=user))
    if user.has_perm(PAY_PERM):
        cond |= Q(status__in=PAYABLE)
    return qs.filter(cond).distinct()


def can_see(user, req):
    return (user.has_perm("payments.view_all_requests") or (user.has_perm(PAY_PERM) and req.status in PAYABLE)
            or req.holder_id in ranks.desk_ids(user) or heads_its_budget(user, req)
            or req.participants.filter(pk=user.pk).exists())


def heads_its_budget(user, req):
    """The head of the department whose budget the request is charged to. This only lets them read
    it: every action below still asks for the desk, the part taken or the payment right."""
    return req.budget_line_id is not None and req.budget_line.department.head_id == user.pk


def is_holder(user, req):
    """The request is on this person's desk, or on the desk of a leader they act for today."""
    return req.holder_id is not None and req.holder_id in ranks.desk_ids(user)


def acting_for(user, req):
    """The away leader whose desk this person is acting on, if any."""
    if req.holder_id and req.holder_id != user.pk and is_holder(user, req):
        return req.holder  # covering a request that was already on the leader's desk
    if req.holder_id == user.pk and req.status == Status.IN_REVIEW:
        last = req.steps.order_by("-pk").first()
        if last and last.to_user_id == user.pk and last.to_acting_for_id:
            return last.to_acting_for  # tagged as the Ag. stand-in
    return None


def can_forward(user, req):
    return req.status == Status.IN_REVIEW and is_holder(user, req)


def can_approve(user, req):
    """Final approval is for Directors and Ag. Directors holding the request."""
    return can_forward(user, req) and ranks.is_director(user)


def can_prepare(user, req):
    """Anyone with "Payment initiation" may enter the payment details of an approved request,
    and correct them until it is paid."""
    return req.status in (Status.APPROVED, Status.READY) and user.has_perm(PAY_PERM)


can_pay = can_prepare  # older name


def can_pass_payment(user, req):
    """A payment officer may hand an approved request to a fellow officer."""
    return req.status == Status.APPROVED and user.has_perm(PAY_PERM)


def can_release(user, req):
    """Complete the payment with an SMS code: a payment officer, once the details are entered."""
    return req.status == Status.READY and user.has_perm(PAY_PERM)


def can_cancel(user, req):
    """Anyone who has taken part (or covers the holder's desk) may stop an open request."""
    return req.is_open and req.status != Status.SENDING and (req.participants.filter(pk=user.pk).exists() or is_holder(user, req))


def send_options(user, req=None):
    """Who this person may send to next: [(person, acting_for)].

    Under review it is the next rank up; once approved, a fellow payment officer."""
    if req is not None and req.status == Status.APPROVED:
        return [(p, None) for p in payment_officers(exclude=user)]
    return ranks.next_desks(user)


def _check_target(user, req, to_user):
    for person, stand_in_for in send_options(user, req):
        if person.pk == to_user.pk:
            return stand_in_for
    raise NotAllowed(gettext("That person cannot be sent this request at this stage."))


# ---------------------------------------------------------------- steps
def _url(req):
    return reverse("request_detail", args=[req.pk])


def _money(req):
    return f"{req.currency} {req.amount:,.0f}"


def _as(to_user, stand_in_for):
    return f" (as Ag. for {stand_in_for.full_name})" if stand_in_for else ""


def submit(req, user, to_user, note="", attachment=None):
    """Save a new request and send it to its first reviewer, the next leader up."""
    try:
        stand_in_for = _check_target(user, None, to_user)
    except NotAllowed:
        raise NotAllowed(gettext("Send it to the next leader up in your department."))
    from budgets import services as budget
    with transaction.atomic():
        if req.budget_line_id:
            try:
                line = budget.check_and_reserve(req.budget_line_id, req.amount)
            except budget.BudgetError as error:
                raise OverBudget(str(error))
            req.category = line.category
        elif budget.budget_required():
            raise OverBudget(gettext("Choose the budget item this request is paid from."))
        req.requested_by, req.holder, req.status = user, to_user, Status.IN_REVIEW
        req.save()
        req.participants.add(user, to_user)
        RequestStep.objects.create(request=req, action=Action.SUBMITTED, author=user, to_user=to_user,
                                   to_acting_for=stand_in_for, note=note, attachment=attachment or "")
    notify([to_user], f"{user.full_name} sent you {req.number} “{req.title}” ({_money(req)}) for review"
                      f"{_as(to_user, stand_in_for)}.", _url(req), user, icon="send", tone="amber")
    return req


def forward(req, user, to_user, note="", attachment=None):
    """Send it one rank up (under review), or to a fellow payment officer (once approved)."""
    if req.status == Status.APPROVED:
        if not can_pass_payment(user, req):
            raise NotAllowed(gettext("Only payment officers can pass this payment on."))
        covering = None
    else:
        if not can_forward(user, req):
            raise NotAllowed(gettext("Only the person the request is with can forward it."))
        covering = acting_for(user, req)
    try:
        stand_in_for = _check_target(user, req, to_user)
    except NotAllowed:
        raise NotAllowed("Choose a fellow payment officer." if req.status == Status.APPROVED
                         else "You can only send it to the next leader up.")
    with transaction.atomic():
        RequestStep.objects.create(request=req, action=Action.FORWARDED, author=user, to_user=to_user,
                                   acting_for=covering, to_acting_for=stand_in_for, note=note,
                                   attachment=attachment or "")
        req.holder = to_user
        req.save(update_fields=["holder", "updated_at"])
        req.participants.add(user, to_user)
    if req.status == Status.APPROVED:
        notify([to_user], f"{user.full_name} passed {req.number} “{req.title}” to you: please pay {_money(req)}.",
               _url(req), user, icon="banknote", tone="green")
    else:
        notify([to_user], f"{user.full_name} forwarded {req.number} “{req.title}” ({_money(req)}) to you"
                          f"{_as(to_user, stand_in_for)}.", _url(req), user, icon="send", tone="amber")
        notify([req.requested_by], f"{req.number} moved on: {user.full_name} forwarded it to "
                                   f"{to_user.full_name}.", _url(req), user, icon="send", tone="blue")
    return req


def approve(req, user, payer, note="", attachment=None):
    """Director's approval (Directors and Ag. Directors): tag the accountant who pays it."""
    if not can_approve(user, req):
        raise NotAllowed(gettext("Only a Director or Ag. Director holding the request can approve it."))
    if not payer.is_active or not payer.has_perm(PAY_PERM):
        raise NotAllowed(gettext("Tag someone who can initiate payments."))
    covering = acting_for(user, req)
    with transaction.atomic():
        RequestStep.objects.create(request=req, action=Action.APPROVED, author=user, to_user=payer,
                                   acting_for=covering, note=note, attachment=attachment or "")
        req.status, req.holder = Status.APPROVED, payer
        req.approved_by, req.approved_at = user, timezone.now()
        req.save(update_fields=["status", "holder", "approved_by", "approved_at", "updated_at"])
        req.participants.add(user, payer)
    notify([payer], f"{user.full_name} approved {req.number} “{req.title}”: please pay "
                    f"{_money(req)}{' to ' + req.payee if req.payee else ''}.", _url(req), user,
           icon="banknote", tone="green")
    notify([req.requested_by], f"{req.number} was approved by {user.full_name} and sent to the accountant.",
           _url(req), user, icon="check", tone="green")
    return req


def cancel(req, user, reason):
    reason = (reason or "").strip()
    if not reason:
        raise NotAllowed(gettext("Give a reason for cancelling."))
    if not can_cancel(user, req):
        raise NotAllowed(gettext("This request can no longer be cancelled by you."))
    with transaction.atomic():
        RequestStep.objects.create(request=req, action=Action.CANCELLED, author=user,
                                   acting_for=acting_for(user, req), note=reason)
        req.participants.add(user)
        req.status, req.holder = Status.CANCELLED, None
        req.save(update_fields=["status", "holder", "updated_at"])
    notify(req.participants.all(), f"{user.full_name} cancelled {req.number} “{req.title}”: {reason}",
           _url(req), user, icon="x", tone="rose")
    return req


def _give_reference(req):
    """The payment's own reference, e.g. PAY-2026-0012 for DKZ-2026-0012: made once and never changed, and never
    the same as another's because it ends with the request's number."""
    if not req.payment_reference:
        req.payment_reference = f"PAY-{timezone.localdate():%Y}-{req.pk:04d}"


def prepare(req, user, method, institution, account_name, account_number, note="", attachment=None,
            receipt_required=False, via_snippe=False):
    """The accountant says how and where the money goes; the amount stays as approved. Next they
    complete it with an SMS code. Saving again corrects the details, and an earlier code stops working."""
    if not can_prepare(user, req):
        raise NotAllowed(gettext("You cannot prepare the payment of this request."))
    with transaction.atomic():
        req = PaymentRequest.objects.select_for_update().get(pk=req.pk)
        if req.status not in (Status.APPROVED, Status.READY):
            raise NotAllowed(gettext("This request has already been dealt with."))
        RequestStep.objects.create(request=req, action=Action.PREPARED, author=user, note=note,
                                   attachment=attachment or "")
        req.status, req.holder = Status.READY, user
        req.payment_method, req.pay_institution = method, institution.strip()
        req.pay_account_name, req.pay_account_number = account_name.strip(), account_number.strip()
        req.prepared_by, req.prepared_at = user, timezone.now()
        _give_reference(req)
        req.receipt_required, req.via_snippe = bool(receipt_required), bool(via_snippe)
        req.save(update_fields=["status", "holder", "payment_method", "pay_institution", "pay_account_name",
                                "pay_account_number", "payment_reference", "prepared_by", "prepared_at",
                                "receipt_required", "via_snippe", "updated_at"])
        req.participants.add(user)
    return req


# ---------------------------------------------------------------- final payment code (SMS)
TOKEN_PURPOSE = "request-payment"


def fingerprint(req):
    """Exactly what the code pays: this request, its amount, the account and its state when the code was sent."""
    text = (f"{req.pk}:{req.amount}:{req.status}:{req.holder_id}:{req.payment_method}:{req.pay_account_number}:"
            f"{req.updated_at.isoformat()}")
    return hashlib.sha256(text.encode()).hexdigest()


def send_payment_code(req, user):
    """Send the accountant a one-time code, by email and SMS, to pay this request."""
    if not can_release(user, req):
        raise NotAllowed(gettext("Only a payment officer can pay it, once the payment details are entered."))
    try:
        return tokens.issue(user, TOKEN_PURPOSE, fingerprint(req),
                            f"pay {req.number}: {_money(req)} to {req.pay_account_name or req.payee or 'the payee'}")
    except tokens.TokenError as error:
        raise NotAllowed(str(error))


def live_code(user, req):
    """The payment code this person was sent for this request, if it still works."""
    from core.models import ApprovalToken
    token = (ApprovalToken.objects.filter(user=user, purpose=TOKEN_PURPOSE, used_at__isnull=True,
                                          expires_at__gt=timezone.now()).order_by("-created_at").first())
    return token if token and token.subject == fingerprint(req) else None


def _why_no_code(user, req):
    """Say plainly why there is no usable code: never sent, expired, used up or locked."""
    from core.models import ApprovalToken
    last = (ApprovalToken.objects.filter(user=user, purpose=TOKEN_PURPOSE, subject=fingerprint(req))
            .order_by("-created_at").first())
    if last is None:
        return "Send yourself a payment code first, then type it to pay."
    if last.used_at is None and last.expires_at <= timezone.now():
        return "The code has expired. Press “New code” and type the new one."
    if last.attempts >= tokens.MAX_ATTEMPTS:
        return "Too many wrong tries: that code is locked. Press “New code” and type the new one."
    return "That code can no longer be used. Press “New code” and type the new one."


def release(req, user, code, note=""):
    """The final payment: check the code (or, when payments need none, the fingerprint of what was shown), then record it as paid, or have Snippe send the money."""
    if not can_release(user, req):
        raise NotAllowed(gettext("You cannot pay this request."))
    if req.via_snippe:
        from . import payouts
        payouts.ensure_possible(req)  # before the code is used up
    checked = fingerprint(req)
    if settings.PAYMENT_OTP:
        token = live_code(user, req)
        if token is None:
            raise NotAllowed(_why_no_code(user, req))
        try:
            tokens.verify(token.pk, user, TOKEN_PURPOSE, checked, code)
        except tokens.TokenError as error:
            raise NotAllowed(str(error))
    elif code != checked:  # without a code, the page says which details the person confirmed
        raise NotAllowed(gettext("The payment details have just changed. Check them and pay again."))
    if req.via_snippe:
        payouts.send(req, user, checked, note)
        req.refresh_from_db()
        return req
    with transaction.atomic():
        req = PaymentRequest.objects.select_for_update().get(pk=req.pk)
        if req.status != Status.READY:
            raise NotAllowed(gettext("This request has already been dealt with."))
        if fingerprint(req) != checked:  # corrected by a colleague a moment ago
            raise NotAllowed(gettext("The payment details have just changed. Check them and ask for a new code."))
        record_paid(req, user, note)
    return req


def record_paid(req, user, note="", payout=None):
    """The request is paid: record it and the expense, and tell people. `payout`: Snippe sent the money."""
    today = timezone.localdate()
    with transaction.atomic():
        RequestStep.objects.create(request=req, action=Action.PAID, author=user, note=note)
        req.status, req.holder, req.paid_by, req.paid_on = Status.PAID, None, user, today
        _give_reference(req)  # prepared before references were automatic
        req.save(update_fields=["status", "holder", "paid_by", "paid_on", "payment_reference", "updated_at"])
        if user:
            req.participants.add(user)
        details = " ".join(x for x in (req.get_payment_method_display(), req.pay_institution,
                                       req.pay_account_number, req.payment_reference) if x)
        who = user.full_name if user else "a former employee"
        how = f"sent with Snippe ({payout.reference})" if payout else "paid with a one-time code" if settings.PAYMENT_OTP else "confirmed without a code"
        test = "[TEST] " if payout and not payout.live else ""  # sandbox: no real money moved
        Expense.objects.create(
            date=today, category=req.category, source=Expense.Source.REQUEST,
            title=f"{test}{req.title} · {req.number}"[:160], payee=req.pay_account_name or req.payee, amount=req.amount,
            payment_request=req, notes=f"{details} · {how} by {who}", created_by=user)
    actor = None if payout else user  # Snippe answers later: the accountant is told too
    if req.approved_by:  # the Director does not confirm the account, so tell them exactly where it went
        notify([req.approved_by], f"{test}{who} paid {req.number} “{req.title}”, which you approved: {_money(req)} to "
                                  f"{req.pay_account_name or req.payee or 'the payee'} ({details}).", _url(req), actor,
               icon="banknote", tone="green")
    notify(req.participants.exclude(pk=req.approved_by_id), f"{test}{req.number} “{req.title}” was paid: {_money(req)}"
                                   f"{' to ' + (req.pay_account_name or req.payee) if (req.pay_account_name or req.payee) else ''} "
                                   f"({req.get_payment_method_display()}).", _url(req), actor,
           icon="banknote", tone="green")
    if req.receipt_required:
        notify([req.requested_by], f"Upload the receipt for {req.number} “{req.title}”: {_money(req)} was paid. "
                                   "Open the request and press Upload receipt.", _url(req) + "#receipt", actor,
               icon="receipt", tone="rose")
    return req


# ---------------------------------------------------------------- receipt after payment
def receipts_missing(user):
    """Paid requests of this person whose receipt was asked for and not uploaded yet."""
    return PaymentRequest.objects.filter(requested_by=user, status=Status.PAID, receipt_required=True,
                                         receipt_uploaded_at__isnull=True)


def can_upload_receipt(user, req):
    """The requester uploads it; the accountant who prepared the payment may do it for them."""
    if not (req.receipt_required and req.status == Status.PAID):
        return False
    return user.is_superuser or user.pk in (req.requested_by_id, req.prepared_by_id)


def upload_receipt(req, user, file, note=""):
    if not can_upload_receipt(user, req):
        raise NotAllowed(gettext("You cannot upload a receipt for this request."))
    if not file:
        raise NotAllowed(gettext("Choose the receipt file to upload."))
    replaced = req.receipt_uploaded_at is not None
    with transaction.atomic():
        step = RequestStep.objects.create(request=req, action=Action.RECEIPT, author=user, note=note,
                                          attachment=file)
        from documents.services import receive_receipt
        receive_receipt(req, step, user)  # also kept in the library, in the payment receipts folder
        req.receipt_uploaded_at = timezone.now()
        req.save(update_fields=["receipt_uploaded_at", "updated_at"])
        req.participants.add(user)
    told = [p for p in (req.prepared_by, req.paid_by, req.requested_by) if p and p.pk != user.pk]
    notify(told, f"{user.full_name} {'replaced' if replaced else 'uploaded'} the receipt for {req.number} "
                 f"“{req.title}”.", _url(req) + "#receipt", user, icon="receipt", tone="green")
    return req


# ---------------------------------------------------------------- the stage tracker
def stages(req, steps):
    """The people the request has passed through, first to last, with how far each got.

    The page lists them bottom to top, like the chain of leaders.
    state: done | current | stopped | waiting."""
    # Entering the details is not a desk of its own: the same accountant then pays. Older requests
    # went back to the Director, who paid them; that step is kept. Nor is sending the money with Snippe.
    steps = [s for s in steps if s.action not in (Action.SENT, Action.FAILED)]
    steps = [s for s, nxt in zip(steps, [*steps[1:], None])
             if s.action != Action.PREPARED or (s.to_user_id and nxt and nxt.author_id == s.to_user_id)]
    out = [{"person": req.requested_by, "role": "Requested", "state": "done", "at": req.created_at}]
    approved = False
    for i, step in enumerate(steps):
        approved = approved or step.action == Action.APPROVED
        if not step.to_user_id:
            continue
        nxt = steps[i + 1] if i + 1 < len(steps) else None
        stage = {"person": step.to_user, "acting_for": step.to_acting_for, "at": None, "is_payment": approved}
        if nxt and nxt.action == Action.CANCELLED and nxt.author_id != step.to_user_id:
            stage.update(state="stopped", role="Stopped")
        elif nxt and nxt.author_id == step.to_user_id:
            role = {Action.FORWARDED: "Passed on" if approved else "Recommended", Action.APPROVED: "Approved",
                    Action.PREPARED: "Prepared payment", Action.RETURNED: "Returned",
                    Action.PAID: "Paid", Action.CANCELLED: "Cancelled",
                    Action.RECEIPT: "Receipt"}[nxt.action]
            stage.update(state="stopped" if nxt.action == Action.CANCELLED else "done", at=nxt.created_at, role=role)
        elif nxt:  # someone else acted on this desk (an Ag., or a fellow payment officer)
            who = nxt.author.full_name if nxt.author else "someone"
            stage.update(state="stopped" if nxt.action == Action.CANCELLED else "done", at=nxt.created_at,
                         role=f"Ag. {who}" if nxt.acting_for_id else f"By {who}")
        elif req.status == Status.CANCELLED:
            stage.update(state="stopped", role="Stopped")
        else:
            role = "Reviewing"
            if approved:
                role = {Status.READY: "Final payment", Status.SENDING: "Sending the money"}.get(req.status, "Preparing payment")
            stage.update(state="current", role=role)
        out.append(stage)
    if req.status == Status.IN_REVIEW:
        out.append({"person": None, "role": "Waiting", "state": "waiting", "is_payment": True})
    return out
