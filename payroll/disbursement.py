"""
Paying an approved payroll: from the director's payroll approval to the money
reaching each receiver's account.

1. Approving a payroll splits it into payments, one per receiver: net salaries
   (a line per employee), PAYE, NSSF (employee + employer shares), NHIF, HESLB,
   SDL, WCF and one per other deduction (SACCOS, loans...). Together they add
   up to the payroll's total cost.
2. Payment initiation (accountants, "payments.process_payment"): each line
   starts with the receiver's account (an employee's bank account from their
   profile, else their mobile money number; an institution's account as used
   for the previous payroll). The accountant confirms or changes it, may switch
   to mobile money, and presses Pay: the payment waits for final approval.
3. Final approval ("payroll.disburse_payroll", e.g. a director): the approver
   asks for a one-time code (SMS; printed in the server console for now), types
   it, and the payments are released to the accounts shown. They may instead
   return a payment to the accountant with a reason. Whoever initiated a
   payment cannot approve it (superusers excepted).
4. The accountant may have chosen Snippe to send the money: the released lines
   are then "sending" until Snippe says they arrived (see sending.py). Lines
   Snippe cannot pay, and all lines without it, are paid by hand and count as
   paid when the director releases them.

Expenses are recorded as the money is paid: each payment records its own
expense lines (net salaries; NSSF records its employee and employer shares...),
so once every payment is paid the expenses add up to the payroll's total cost.
"""
import hashlib
from collections import OrderedDict
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Permission
from django.db import transaction
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils import timezone

from core import tokens
from core.notify import notify
from employees.models import Employee
from finance.models import Expense
from payments import payouts, snippe
from payments.models import Payout

from .models import PaymentAction, PaymentLine, PayrollPayment
from django.utils.translation import gettext

ZERO = Decimal("0.00")
INITIATE_PERM = "payments.process_payment"
APPROVE_PERM = "payroll.disburse_payroll"
TOKEN_PURPOSE = "payroll-disbursement"
FEE = "Snippe fees"
Status, Kind, State = PayrollPayment.Status, PaymentAction.Kind, PaymentLine.State

# (key, title, paid to, expense category, [(entry field, breakdown label)]), in display order.
PAYMENT_PLAN = [
    ("net", "Net salaries", "Employees", Expense.Category.SALARIES, [("net", "Take-home pay")]),
    ("paye", "PAYE", "TRA", Expense.Category.PAYE, [("paye", "Income tax deducted")]),
    ("nssf", "NSSF contributions", "NSSF", Expense.Category.NSSF,
     [("nssf", "Employee share"), ("employer_nssf", "Employer share")]),
    ("nhif", "NHIF contributions", "NHIF", Expense.Category.NHIF,
     [("nhif", "Employee share"), ("employer_nhif", "Employer share")]),
    ("heslb", "HESLB loan repayments", "HESLB", Expense.Category.HESLB, [("heslb", "Deducted from employees")]),
    ("sdl", "Skills Development Levy (SDL)", "TRA", Expense.Category.SDL, [("sdl", "Paid by the company")]),
    ("wcf", "Workers Compensation Fund (WCF)", "WCF", Expense.Category.WCF, [("wcf", "Paid by the company")]),
]


class NotAllowed(Exception):
    pass


def expense_keys(payment_key):
    """The expense lines (payroll.services.expense_lines keys) a payment pays."""
    for key, _title, _payee, _category, parts in PAYMENT_PLAN:
        if key == payment_key:
            return [field for field, _label in parts]
    return [payment_key]  # other deductions: one line, same key


TEST = "[TEST] "  # sandbox: no real money moved


def sync_expenses(payment, user):
    """Make the expenses say what this payment has paid so far, and what Snippe charged for it. Repeating it changes
    nothing. Net salaries grow with each employee paid; the other payments have one receiver: all or nothing."""
    from .services import expense_lines
    payroll = payment.payroll
    keys = expense_keys(payment.key)
    who = payment.approved_by.full_name if payment.approved_by else "a former employee"
    how = "with SMS code" if settings.PAYMENT_OTP else "without a code"
    sent = Payout.objects.filter(line__payment=payment)
    test = TEST if sent.filter(status=Payout.Status.COMPLETED, live=False).exists() else ""

    def keep(title, amount, **details):
        same = payroll.expenses.filter(title__in=[title, TEST + title], payee=details["payee"], source=details["source"])
        if not amount:
            same.delete()
        elif not same.update(amount=amount, title=test + title):
            Expense.objects.create(title=test + title, amount=amount, payroll=payroll, created_by=user, **details)

    for l in expense_lines(list(payroll.entries.all())):
        if l["key"] in keys and l["amount"]:
            amount = payment.paid_amount if payment.is_net else l["amount"] if not payment.due else ZERO
            keep(f"{l['title']} · {payroll.label}", amount, date=payroll.pay_date, category=l["category"],
                 source=l["source"], payee=l["payee"], notes=f"{payment.number} · released {how} by {who}")
    charged = sent.filter(status__in=[Payout.Status.COMPLETED, Payout.Status.REVERSED])  # returned when a payout fails
    fees = charged.aggregate(t=Sum("fee"))["t"] or ZERO
    keep(f"{FEE} · {payment.number}", fees, date=timezone.localdate(), category=Expense.Category.OTHER,
         source=Expense.Source.EMPLOYER, payee="Snippe", notes=f"{payment.number} · {payment.title}")


# ---------------------------------------------------------------- making the payments
def payment_plan(entries):
    """The payments a payroll needs: [{key, title, payee, category, amount, breakdown}] with an
    amount above zero. Net salaries + every deduction + employer contributions = total cost."""
    from .services import other_key

    plan = []
    for key, title, payee, category, parts in PAYMENT_PLAN:
        breakdown = [{"label": label, "amount": sum((getattr(e, field) for e in entries), ZERO)}
                     for field, label in parts]
        plan.append({"key": key, "title": title, "payee": payee, "category": category,
                     "amount": sum((b["amount"] for b in breakdown), ZERO),
                     "breakdown": [b for b in breakdown if b["amount"]] if len(breakdown) > 1 else []})
    others = OrderedDict()
    for e in entries:
        for o in e.other_deductions:
            name = o["name"].strip()
            item = others.setdefault(other_key(name), {"key": other_key(name), "title": name, "payee": name,
                                                       "category": Expense.Category.DEDUCTION, "amount": ZERO,
                                                       "breakdown": []})
            item["amount"] += Decimal(o["amount"])
    plan += list(others.values())
    return [p for p in plan if p["amount"] > 0]


def _previous_account(key, payroll):
    """The account an institution was paid on last time, to start this payroll's line from."""
    line = (PaymentLine.objects.filter(payment__key=key, entry__isnull=True)
            .exclude(payment__payroll=payroll).exclude(account_number="")
            .order_by("-payment__payroll__year", "-payment__payroll__month", "-pk").first())
    if line is None:
        return {}
    return {"method": line.method, "institution": line.institution, "account_name": line.account_name,
            "account_number": line.account_number}


def _entry_line(payment, entry):
    pay_to = entry.employee.pay_to() if entry.employee else {}
    return PaymentLine(payment=payment, entry=entry, name=entry.full_name, employee_no=entry.employee_no,
                       amount=entry.net, method=pay_to.get("method", ""),
                       institution=pay_to.get("institution", ""),
                       account_name=pay_to.get("account_name") or entry.full_name,
                       account_number=pay_to.get("account_number", ""))


def _default_lines(payment):
    if payment.is_net:
        entries = payment.payroll.entries.filter(net__gt=0).select_related("employee")
        return [_entry_line(payment, e) for e in entries]
    known = _previous_account(payment.key, payment.payroll)
    return [PaymentLine(payment=payment, name=payment.payee, amount=payment.amount,
                        method=known.get("method", PaymentLine.Method.BANK),
                        institution=known.get("institution", ""),
                        account_name=known.get("account_name", payment.payee),
                        account_number=known.get("account_number", ""))]


def create_payments(payroll, user):
    """Split an approved payroll into its payments (called inside the approval transaction)."""
    entries = list(payroll.entries.all())
    for position, item in enumerate(payment_plan(entries)):
        payment = PayrollPayment.objects.create(
            payroll=payroll, key=item["key"], position=position, title=item["title"], payee=item["payee"],
            category=item["category"], amount=item["amount"],
            breakdown=[{"label": b["label"], "amount": str(b["amount"])} for b in item["breakdown"]])
        PaymentLine.objects.bulk_create(_default_lines(payment))
        PaymentAction.objects.create(payment=payment, kind=Kind.CREATED, by=user)
    officers = people_with(INITIATE_PERM)
    if payroll.payments.exists():
        notify(officers, f"The {payroll.label} payroll was approved: {payroll.payments.count()} payments "
                         f"({payroll.currency} {payroll.total_cost:,.0f}) are ready for payment initiation.",
               reverse("payment_queue") + "?tab=payroll", user, icon="banknote", tone="green")


# ---------------------------------------------------------------- who may do what
def people_with(perm):
    """Active employees holding a permission: through a role, directly, or as superuser."""
    app_label, codename = perm.split(".")
    permission = Permission.objects.filter(content_type__app_label=app_label, codename=codename).first()
    query = Q(is_superuser=True)
    if permission:
        query |= Q(groups__permissions=permission) | Q(user_permissions=permission)
    return Employee.objects.filter(query, is_active=True).distinct()


def can_view(user, payment=None):
    return any(user.has_perm(p) for p in (INITIATE_PERM, APPROVE_PERM, "payroll.view_payroll"))


def can_edit(user, payment):
    return payment.is_waiting and user.has_perm(INITIATE_PERM)


def can_approve(user, payment):
    """Final approval needs the permission and, except for superusers, someone other than the
    accountant who initiated the payment."""
    if not (payment.is_pending and user.has_perm(APPROVE_PERM)):
        return False
    return user.is_superuser or payment.initiated_by_id != user.pk


def awaiting_approval(user):
    """Payments this person may release now."""
    pending = PayrollPayment.objects.filter(status=Status.PENDING).select_related("payroll", "initiated_by")
    return [p for p in pending if can_approve(user, p)]


# ---------------------------------------------------------------- accountant
def _locked(payment, status):
    payment = PayrollPayment.objects.select_for_update().get(pk=payment.pk)
    if payment.status != status:
        raise NotAllowed(gettext("{0} is already {1}.").format(payment.number, payment.get_status_display().lower()))
    return payment


def save_lines(payment, user, forms):
    """Keep the accountant's changes to the receivers' accounts. forms: bound, valid LineForms."""
    if not can_edit(user, payment):
        raise NotAllowed(gettext("These accounts can no longer be changed."))
    # Only existing lines of this payment: a forged form cannot add a receiver.
    changed = [f for f in forms if f.instance.pk and f.instance.payment_id == payment.pk and f.has_changed()
               and f.instance.state == State.UNPAID]
    if not changed:
        return 0
    with transaction.atomic():
        _locked(payment, Status.WAITING)
        for form in changed:
            line = form.save(commit=False)
            # Only while unpaid: Snippe may have reported it paid since the page was opened.
            if not PaymentLine.objects.filter(pk=line.pk, state=State.UNPAID).update(
                    edited=True, **{name: getattr(line, name) for name in form._meta.fields}):
                raise NotAllowed(gettext("{0} has been paid in the meantime. Open the payment again.").format(line.name))
        names = ", ".join(f.instance.name for f in changed[:5]) + (f" and {len(changed) - 5} more"
                                                                    if len(changed) > 5 else "")
        PaymentAction.objects.create(payment=payment, kind=Kind.EDITED, by=user, note=f"Changed: {names}.")
    return len(changed)


def reset_lines(payment, user):
    """Throw away the accountant's changes: start again from the employees' profiles."""
    if not can_edit(user, payment):
        raise NotAllowed(gettext("These accounts can no longer be changed."))
    with transaction.atomic():
        _locked(payment, Status.WAITING)
        defaults = {line.entry_id: line for line in _default_lines(payment)}
        for line in payment.lines.filter(state=State.UNPAID):
            fresh = defaults.get(line.entry_id)
            if fresh is not None:
                for name in ("method", "institution", "account_name", "account_number", "reference", "edited"):
                    setattr(line, name, getattr(fresh, name))
                line.save()
        PaymentAction.objects.create(payment=payment, kind=Kind.EDITED, by=user,
                                     note="Accounts reset to the profile details.")


def incomplete_lines(payment):
    return [line for line in payment.lines.all() if line.state == State.UNPAID and not line.is_complete]


def initiate(payment, user, note="", via_snippe=False):
    """Pay: send the payment, with the accounts as they are now, for final approval. `via_snippe`: Snippe sends the
    money, except to receivers it cannot pay. After a try that failed for some, only those are paid."""
    from . import sending
    if not can_edit(user, payment):
        raise NotAllowed(gettext("You cannot initiate this payment."))
    missing = incomplete_lines(payment)
    if missing:
        names = ", ".join(line.name for line in missing[:5])
        raise NotAllowed(gettext("Add the method, bank or network and account number for {0} receiver{1}: {2}{3}.").format(len(missing), 's' if len(missing) != 1 else '', names, '…' if len(missing) > 5 else ''))
    if via_snippe and snippe.problem():
        raise NotAllowed(gettext("{0} To pay by hand, untick Snippe.").format(snippe.problem()))
    with transaction.atomic():
        payment = _locked(payment, Status.WAITING)
        unpaid = list(payment.lines.filter(state=State.UNPAID))
        problems = {line.pk: sending.problem(line, payment) if via_snippe else "by hand" for line in unpaid}
        if via_snippe and all(problems.values()):
            raise NotAllowed(gettext("{0} To pay by hand, untick Snippe.").format(problems[unpaid[0].pk]))
        for line in unpaid:
            line.via_snippe = not problems[line.pk]
        PaymentLine.objects.bulk_update(unpaid, ["via_snippe"])
        total = sum((line.amount for line in payment.lines.all()), ZERO)
        if total != payment.amount:
            raise NotAllowed(gettext("The lines add up to {0:,.2f}, not {1:,.2f}. Reset the accounts.").format(total, payment.amount))
        payment.status, payment.initiated_by, payment.initiated_at = Status.PENDING, user, timezone.now()
        payment.save(update_fields=["status", "initiated_by", "initiated_at"])
        PaymentAction.objects.create(payment=payment, kind=Kind.INITIATED, by=user, note=note.strip())
    notify(people_with(APPROVE_PERM), f"{user.full_name} sent {payment.title} · {payment.payroll.label} "
                                      f"({payment.payroll.currency} {payment.due:,.0f}) for final approval.",
           reverse("approvals"), user, icon="banknote", tone="amber")
    return payment


# ---------------------------------------------------------------- final approval
def fingerprint(payments):
    """Exactly what is being approved: which payments, when each was sent, and who receives how much, where and how."""
    lines = PaymentLine.objects.filter(payment__in=payments, state=State.UNPAID).order_by("pk")
    text = "|".join([f"{p.pk}:{p.amount}:{p.initiated_at.isoformat() if p.initiated_at else ''}"
                     for p in sorted(payments, key=lambda p: p.pk)]
                    + [repr((l.pk, str(l.amount), l.method, l.institution, l.account_name, l.account_number, l.reference,
                             l.via_snippe)) for l in lines])
    return hashlib.sha256(text.encode()).hexdigest()


def _approvable(user, ids):
    payments = list(PayrollPayment.objects.filter(pk__in=ids).select_related("payroll"))
    if not payments or len(payments) != len(set(ids)):
        raise NotAllowed(gettext("Choose at least one payment waiting for approval."))
    refused = [p for p in payments if not can_approve(user, p)]
    if refused:
        p = refused[0]
        if not p.is_pending:
            raise NotAllowed(gettext("{0} is no longer waiting for approval.").format(p.number))
        raise NotAllowed(gettext("You sent {0} for approval, so someone else must approve it.").format(p.number))
    return payments


def _ensure_snippe(payments):
    """Everything that can be known before the code is used up."""
    if snippe.problem() and PaymentLine.objects.filter(payment__in=payments, state=State.UNPAID, via_snippe=True).exists():
        raise NotAllowed(gettext("{0} Or return the payment to the accountant, to be paid by hand.").format(snippe.problem()))


def request_token(user, ids):
    """Send the approver a one-time code for exactly these payments."""
    payments = _approvable(user, ids)
    _ensure_snippe(payments)
    currency = payments[0].payroll.currency
    total = sum((p.due for p in payments), ZERO)
    summary = (f"release {len(payments)} payroll payment{'s' if len(payments) != 1 else ''} "
               f"totalling {currency} {total:,.0f}")
    try:
        token = tokens.issue(user, TOKEN_PURPOSE, fingerprint(payments), summary, needs_code=settings.PAYMENT_OTP)
    except tokens.TokenError as error:
        raise NotAllowed(str(error))
    return token, payments


def approve(user, token_id, code, ids, note=""):
    """Check the code, then release the payments to the accounts their lines show: Snippe sends its lines,
    the others count as paid."""
    from . import sending
    payments = _approvable(user, ids)
    _ensure_snippe(payments)
    try:
        tokens.verify(token_id, user, TOKEN_PURPOSE, fingerprint(payments), code, needs_code=settings.PAYMENT_OTP)
    except tokens.TokenError as error:
        raise NotAllowed(str(error))
    now = timezone.now()
    with transaction.atomic():
        locked = list(PayrollPayment.objects.select_for_update().filter(pk__in=ids, status=Status.PENDING))
        if len(locked) != len(payments) or fingerprint(locked) != fingerprint(payments):
            raise NotAllowed(gettext("Someone else dealt with these payments a moment ago."))
        by_hand = {}
        for p in locked:
            lines = list(p.lines.filter(state=State.UNPAID))
            to_send = [line for line in lines if line.via_snippe]
            by_hand[p.pk] = [line for line in lines if not line.via_snippe]
            # The change of status is the lock: of two people releasing at once, one finds nothing to change.
            status = Status.SENDING if to_send else Status.PAID
            p.paid_amount += sum((line.amount for line in by_hand[p.pk]), ZERO)
            if not PayrollPayment.objects.filter(pk=p.pk, status=Status.PENDING).update(
                    status=status, approved_by=user, approved_at=now, paid_amount=p.paid_amount):
                raise NotAllowed(gettext("Someone else dealt with these payments a moment ago."))
            p.status, p.approved_by, p.approved_at = status, user, now
            for group, state in ((to_send, State.SENDING), (by_hand[p.pk], State.PAID)):
                PaymentLine.objects.filter(pk__in=[line.pk for line in group]).update(state=state)
            PaymentAction.objects.create(payment=p, kind=Kind.SENT if to_send else Kind.APPROVED, by=user, note=note.strip())
            for line in to_send:
                sending.queue(line, p, user, note.strip())
            sync_expenses(p, user)
    for p in locked:
        _tell_receivers(p, user, by_hand[p.pk])
    if any(p.is_sending for p in locked):
        # Saved first, asked second: if the server stops here, the payouts are still known.
        payouts.send_queued()
        for p in locked:
            p.refresh_from_db()
    return locked


def return_payment(payment, user, reason):
    """Send a payment back to the accountant, e.g. to correct an account number."""
    reason = (reason or "").strip()
    if not reason:
        raise NotAllowed(gettext("Give a reason for cancelling the payment."))
    if not can_approve(user, payment):
        raise NotAllowed(gettext("You cannot cancel this payment."))
    with transaction.atomic():
        payment = _locked(payment, Status.PENDING)
        initiator = payment.initiated_by
        payment.status, payment.initiated_by, payment.initiated_at = Status.WAITING, None, None
        payment.save(update_fields=["status", "initiated_by", "initiated_at"])
        PaymentAction.objects.create(payment=payment, kind=Kind.RETURNED, by=user, note=reason)
    notify([initiator], f"{user.full_name} returned {payment.title} · {payment.payroll.label}: {reason}",
           payment.get_absolute_url(), user, icon="x", tone="rose")
    return payment


def _tell_receivers(payment, user, by_hand):
    done = "is being sent with Snippe" if payment.is_sending else "released"
    notify([payment.initiated_by], f"{user.full_name} approved {payment.title} · {payment.payroll.label}: "
                                   f"{payment.payroll.currency} {payment.amount:,.0f} {done}.",
           payment.get_absolute_url(), user, icon="check", tone="green")
    tell_employees(payment, by_hand, user)


def tell_employees(payment, lines, actor, test=False):
    """Tell employees their salary was paid."""
    if not payment.is_net:
        return
    from core.templatetags.ui import masked
    for line in lines:
        employee = line.entry.employee if line.entry else None
        if employee is not None:
            notify([employee], f"{TEST if test else ''}Your {payment.payroll.label} salary of {payment.payroll.currency} "
                               f"{line.amount:,.0f} was sent to {line.institution} {masked(line.account_number)}.",
                   reverse("my_payslips"), actor, icon="banknote", tone="green")


def has_started(payroll):
    """Some of its payments were sent for approval, sent to Snippe or paid: it cannot be deleted."""
    return (payroll.payments.exclude(status=Status.WAITING).exists()
            or Payout.objects.filter(line__payment__payroll=payroll).exists())
