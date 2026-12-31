"""
Budget figures and rules: how much of each item is used, reserved and left; which
items a person may charge a request to; the check that stops a request when an
item has run out; and adding or reducing funds.
"""
from django.db import transaction
from django.db.models import DecimalField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from core.notify import notify

from .models import ZERO, BudgetAdjustment, BudgetLine, BudgetPeriod
from django.utils.translation import gettext

MANAGE = "budgets.manage_budget"
ADJUST = "budgets.adjust_budget"
VIEW = "budgets.view_budget"


class BudgetError(Exception):
    pass


def _money(value):
    from core.models import CompanySettings
    return f"{CompanySettings.load().currency} {value:,.2f}".replace(".00", "")


# ---------------------------------------------------------------- figures
def _sum(model_qs, field="amount"):
    money = DecimalField(max_digits=18, decimal_places=2)
    return Coalesce(Subquery(model_qs.values("_g").annotate(t=Sum(field)).values("t")[:1], output_field=money),
                    Value(ZERO), output_field=money)


def with_figures(qs=None):
    """Budget items with `added`, `used` (paid requests) and `reserved` (open requests)."""
    from payments.models import PaymentRequest
    S = PaymentRequest.Status
    qs = BudgetLine.objects.all() if qs is None else qs
    requests = PaymentRequest.objects.filter(budget_line=OuterRef("pk")).annotate(_g=Value(1))
    added = BudgetAdjustment.objects.filter(line=OuterRef("pk")).annotate(_g=Value(1))
    return qs.select_related("department", "period").annotate(
        added=_sum(added),
        used=_sum(requests.filter(status=S.PAID)),
        reserved=_sum(requests.filter(status__in=[S.IN_REVIEW, S.APPROVED, S.READY, S.SENDING])),
    )


def line_with_figures(pk):
    return with_figures(BudgetLine.objects.filter(pk=pk)).first()


def totals(lines):
    keys = ("planned", "added_amount", "total", "used_amount", "reserved_amount", "available", "balance")
    out = {k: sum((getattr(l, k) for l in lines), ZERO) for k in keys}
    total = out["total"]
    out["used_pct"] = min(100, round(out["used_amount"] / total * 100)) if total > 0 else 0
    out["taken_pct"] = min(100, round((out["used_amount"] + out["reserved_amount"]) / total * 100)) if total > 0 else 0
    out["reserved_pct"] = max(0, out["taken_pct"] - out["used_pct"])
    out["count"] = len(lines)
    out["finished"] = sum(1 for l in lines if l.state == "finished")
    out["low"] = sum(1 for l in lines if l.state == "low")
    return out


def by_department(lines):
    """[{department, lines, totals}] in department order."""
    groups = {}
    for line in lines:
        groups.setdefault(line.department, []).append(line)
    return [{"department": d, "lines": ls, "totals": totals(ls)}
            for d, ls in sorted(groups.items(), key=lambda kv: kv[0].name.lower())]


# ---------------------------------------------------------------- periods
def open_period(day=None):
    """The budget period that takes requests on this day, if any."""
    day = day or timezone.localdate()
    return BudgetPeriod.objects.filter(start_date__lte=day, end_date__gte=day, is_closed=False).first()


def default_period():
    """The period to show first: the open one, else the latest that has started, else the newest."""
    today = timezone.localdate()
    return (open_period(today) or BudgetPeriod.objects.filter(start_date__lte=today).first()
            or BudgetPeriod.objects.order_by("start_date").first())


def budget_required(day=None):
    """Requests must be charged to a budget item once a period is open."""
    return open_period(day) is not None


def picks_any_department(user):
    """Who may charge a request to another department's budget: those who see every department's
    budget ("budgets.view_budget"). Everyone else uses their own, and needs one on their profile."""
    return user.has_perm(VIEW)


def lines_for(user, day=None, department=None):
    """The items this person may charge a request to in the open period: their own department's,
    or (for those who pick any department) the chosen department's, or every item."""
    period = open_period(day)
    if period is None:
        return BudgetLine.objects.none()
    qs = BudgetLine.objects.filter(period=period)
    if not picks_any_department(user):
        qs = qs.filter(department_id=user.department_id)
    elif department is not None:
        qs = qs.filter(department=department)
    return with_figures(qs).order_by("name")


# ---------------------------------------------------------------- the check on each request
def check_and_reserve(line_id, amount, exclude_request=None):
    """Lock the item and make sure `amount` fits in what is left. Call inside a transaction,
    right before saving the request, so two requests cannot both take the last of an item."""
    BudgetLine.objects.select_for_update().filter(pk=line_id).first()  # lock the row
    line = line_with_figures(line_id)
    if line is None:
        raise BudgetError(gettext("That budget item no longer exists."))
    if not line.period.takes_requests:
        raise BudgetError(gettext("The budget period {0} is {1}: choose an item of the open period.").format(line.period, line.period.state_label.lower()))
    available = line.available
    if exclude_request is not None and exclude_request.budget_line_id == line.pk and exclude_request.is_open:
        available += exclude_request.amount
    if available <= 0:
        raise BudgetError(gettext("The budget for “{0}” ({1}) is finished. Ask the accountant to add funds to this budget item before requesting.").format(line.name, line.department))
    if amount > available:
        raise BudgetError(gettext("Only {0} is left on “{1}” ({2}). Lower the amount, or ask the accountant to add funds to this budget item.").format(_money(available), line.name, line.department))
    return line


def request_view(req):
    """What reviewers see on a request: the item's budget and how this request fits in it."""
    if not req.budget_line_id:
        return None
    line = line_with_figures(req.budget_line_id)
    this = req.amount if req.is_open else ZERO
    other_reserved = line.reserved_amount - this
    return {
        "line": line,
        "this": req.amount,
        "is_open": req.is_open,
        "other_reserved": other_reserved,
        "left_after": line.total - line.used_amount - line.reserved_amount,
        "left_before": line.total - line.used_amount - other_reserved,
        "over": line.available < 0,
    }


# ---------------------------------------------------------------- adding or reducing funds
def adjust(line, user, amount, reason):
    """Add funds (positive amount) or reduce them (negative). A reduction cannot take the
    budget below what is already used and reserved."""
    reason = (reason or "").strip()
    if not reason:
        raise BudgetError(gettext("Give the reason for the change."))
    if not amount:
        raise BudgetError(gettext("Enter an amount."))
    with transaction.atomic():
        BudgetLine.objects.select_for_update().filter(pk=line.pk).first()
        current = line_with_figures(line.pk)
        if amount < 0 and current.total + amount < current.used_amount + current.reserved_amount:
            room = current.total - current.used_amount - current.reserved_amount
            raise BudgetError(gettext("You can reduce this item by at most {0}: the rest is already used or reserved by open requests.").format(_money(max(room, ZERO))))
        if current.total + amount < 0:
            raise BudgetError(gettext("The budget cannot go below zero."))
        adjustment = BudgetAdjustment.objects.create(line=line, amount=amount, reason=reason, created_by=user)
    verb = "added" if amount > 0 else "removed"
    head = current.department.head
    if head and head.pk != user.pk:
        notify([head], f"{user.full_name} {verb} {_money(abs(amount))} {'to' if amount > 0 else 'from'} the "
                       f"budget item “{current.name}” ({current.period}): {reason}",
               current.get_absolute_url(), user, icon="wallet", tone="green" if amount > 0 else "amber")
    return adjustment


def copy_lines(source, target):
    """Copy every item (department, name, kind, planned amount) of one period into another."""
    made = 0
    for line in source.lines.all():
        _, created = BudgetLine.objects.get_or_create(
            period=target, department_id=line.department_id, name=line.name,
            defaults={"category": line.category, "planned": line.planned, "description": line.description})
        made += created
    return made


def visible_lines(user, period):
    """Everything with the view right; otherwise the departments the person heads."""
    qs = BudgetLine.objects.filter(period=period)
    if user.has_perm(VIEW):
        return qs
    return qs.filter(department__head=user)


def can_open_budget(user):
    if user.has_perm(VIEW) or user.has_perm(MANAGE) or user.has_perm(ADJUST):
        return True
    return user.departments_led.exists()

