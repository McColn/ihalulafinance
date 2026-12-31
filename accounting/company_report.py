"""
The company report: one page (and one Excel workbook) over a period, gathering what every
part of the system recorded: money in and out, the financial result, payroll, payment
requests, assets, leave, documents and people.
"""
from collections import OrderedDict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, F, Sum
from django.utils import timezone

from . import ledger, statements
from django.utils.translation import gettext, gettext_lazy
from core.dates import local_date
from core.dates import month_name

ZERO = Decimal("0.00")

PRESETS = [
    ("this_month", gettext_lazy("This month")), ("last_month", gettext_lazy("Last month")), ("this_quarter", gettext_lazy("This quarter")),
    ("this_year", gettext_lazy("This year")), ("last_year", gettext_lazy("Last year")), ("custom", gettext_lazy("Custom dates")),
]


def period(get):
    """(key, start, end, label) from the query string; default this year to date."""
    today = timezone.localdate()
    key = get.get("period", "this_year")
    if key == "this_month":
        start, end = today.replace(day=1), today
    elif key == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
    elif key == "this_quarter":
        start, end = date(today.year, (today.month - 1) // 3 * 3 + 1, 1), today
    elif key == "last_year":
        start, end = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    elif key == "custom":
        start = statements.parse_day(get.get("from"), date(today.year, 1, 1))
        end = statements.parse_day(get.get("to"), today)
        if end < start:
            start, end = end, start
    else:
        key, start, end = "this_year", date(today.year, 1, 1), today
    if start.year == end.year and start.month == 1 and start.day == 1 and end in (date(end.year, 12, 31), today):
        label = f"{start.year}" + (" to date" if end == today and end != date(end.year, 12, 31) else "")
    elif start.day == 1 and start.year == end.year and start.month == end.month:
        label = f"{month_name(start.month)} {start.year}"
    else:
        label = f"{local_date(start):%d %b %Y} – {local_date(end):%d %b %Y}"
    return key, start, end, label


def _pct(part, whole):
    return round(float(part) / float(whole) * 100, 1) if whole else 0


def _bars(rows, value="value"):
    """Add width (share of the biggest) and share (of the total) to [{label, value}]."""
    top = max((r[value] for r in rows), default=0) or 1
    total = sum((r[value] for r in rows), 0) or 0
    for r in rows:
        r["width"] = max(2, round(float(r[value]) / float(top) * 100)) if r[value] else 0
        r["share"] = _pct(r[value], total)
    return rows


def _months(start, end):
    out, day = [], start.replace(day=1)
    while day <= end:
        out.append(day)
        day = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


# ------------------------------------------------------------------ sections
def finance(start, end):
    from finance.models import Expense, Income
    income = Income.objects.filter(date__range=(start, end))
    expenses = Expense.objects.filter(date__range=(start, end))
    money_in = income.aggregate(t=Sum("amount"))["t"] or ZERO
    money_out = expenses.aggregate(t=Sum("amount"))["t"] or ZERO
    labels_in, labels_out = dict(Income.Category.choices), dict(Expense.Category.choices)
    by_in = _bars([{"label": labels_in.get(r["category"], r["category"]), "value": r["t"], "n": r["n"]}
                   for r in income.values("category").annotate(t=Sum("amount"), n=Count("id")).order_by("-t")])
    by_out = _bars([{"label": labels_out.get(r["category"], r["category"]), "value": r["t"], "n": r["n"]}
                    for r in expenses.values("category").annotate(t=Sum("amount"), n=Count("id")).order_by("-t")])
    months = []
    in_by = {(r["date__year"], r["date__month"]): r["t"] for r in
             income.values("date__year", "date__month").annotate(t=Sum("amount"))}
    out_by = {(r["date__year"], r["date__month"]): r["t"] for r in
              expenses.values("date__year", "date__month").annotate(t=Sum("amount"))}
    for m in _months(start, end):
        months.append({"month": m, "in": in_by.get((m.year, m.month), ZERO), "out": out_by.get((m.year, m.month), ZERO)})
    top = max([max(r["in"], r["out"]) for r in months] or [0]) or 1
    for r in months:
        r["in_h"], r["out_h"] = round(float(r["in"]) / float(top) * 100), round(float(r["out"]) / float(top) * 100)
        r["net"] = r["in"] - r["out"]
    return {"money_in": money_in, "money_out": money_out, "net": money_in - money_out, "by_in": by_in,
            "by_out": by_out, "months": months, "scale": top, "half": Decimal(top) / 2, "income_count": income.count(),
            "expense_count": expenses.count()}


def books(start, end, txns):
    pl = statements.income_statement(start, end, txns)
    bs = statements.balance_sheet(end, txns)
    return {"pl": pl, "bs": bs}


def payroll(start, end):
    from payroll.models import Payroll, PayrollPayment
    runs = list(Payroll.objects.filter(pay_date__range=(start, end)).exclude(status=Payroll.Status.CANCELLED)
                .order_by("year", "month"))
    approved = [p for p in runs if p.status == Payroll.Status.APPROVED]
    totals = {k: sum((getattr(p, k) for p in approved), ZERO)
              for k in ("total_gross", "total_deductions", "total_net", "total_employer", "total_cost")}
    paid = PayrollPayment.objects.filter(payroll__in=approved).aggregate(t=Sum("paid_amount"))["t"] or ZERO
    waiting = PayrollPayment.objects.filter(payroll__in=approved).exclude(status=PayrollPayment.Status.PAID)
    top = max((p.total_cost for p in approved), default=0) or 1
    rows = [{"p": p, "width": round(float(p.total_cost) / float(top) * 100) if p.status == "approved" else 0}
            for p in runs]
    return {"runs": rows, "count": len(runs), "approved": len(approved), "pending": len(runs) - len(approved),
            **totals, "paid": paid,
            "waiting_amount": waiting.aggregate(t=Sum(F("amount") - F("paid_amount")))["t"] or ZERO, "waiting": waiting.count(),
            "average_staff": round(sum(p.employee_count for p in approved) / len(approved)) if approved else 0}


def requests(start, end):
    from payments.models import PaymentRequest
    qs = PaymentRequest.objects.filter(created_at__date__range=(start, end))
    labels, tones = dict(PaymentRequest.Status.choices), PaymentRequest.TONES
    statuses = []
    for value, label in PaymentRequest.Status.choices:
        agg = qs.filter(status=value).aggregate(n=Count("id"), t=Sum("amount"))
        statuses.append({"value": value, "label": label, "tone": tones.get(value, "slate"), "count": agg["n"],
                         "amount": agg["t"] or ZERO})
    total = sum(s["count"] for s in statuses)
    for s in statuses:
        s["share"] = _pct(s["count"], total)
    cats = dict(PaymentRequest.Category.choices)
    paid = PaymentRequest.objects.filter(status=PaymentRequest.Status.PAID, paid_on__range=(start, end))
    by_category = _bars([{"label": cats.get(r["category"], r["category"]), "value": r["t"], "n": r["n"]}
                         for r in paid.values("category").annotate(t=Sum("amount"), n=Count("id")).order_by("-t")])
    by_department = _bars([{"label": r["requested_by__department__name"] or gettext("No department"), "value": r["t"],
                            "n": r["n"]} for r in paid.values("requested_by__department__name")
                           .annotate(t=Sum("amount"), n=Count("id")).order_by("-t")[:8]])
    return {"total": total, "statuses": statuses, "by_category": by_category, "by_department": by_department,
            "paid_amount": paid.aggregate(t=Sum("amount"))["t"] or ZERO, "paid_count": paid.count(),
            "open": qs.filter(status__in=["in_review", "approved", "ready", "sending"]).count(), "labels": labels}


def assets(start, end):
    from assets.models import Asset, AssetCategory, Maintenance
    active = list(Asset.objects.exclude(status=Asset.Status.DISPOSED).select_related("category"))
    bought = Asset.objects.filter(purchase_date__range=(start, end))
    disposed = Asset.objects.filter(status=Asset.Status.DISPOSED, disposed_on__range=(start, end))
    maint = Maintenance.objects.filter(date__range=(start, end))
    by_cat = OrderedDict()
    for a in active:
        row = by_cat.setdefault(a.category_id, {"label": a.category.name, "value": 0, "book": ZERO, "cost": ZERO})
        row["value"] += 1
        row["book"] += a.book_value or ZERO
        row["cost"] += a.purchase_cost or ZERO
    return {
        "count": len(active), "cost": sum((a.purchase_cost or ZERO for a in active), ZERO),
        "book": sum((a.book_value or ZERO for a in active), ZERO),
        "assigned": sum(1 for a in active if a.assigned_to_id),
        "bought": bought.count(), "bought_cost": bought.aggregate(t=Sum("purchase_cost"))["t"] or ZERO,
        "disposed": disposed.count(), "disposal_amount": disposed.aggregate(t=Sum("disposal_amount"))["t"] or ZERO,
        "maintenance": maint.count(), "maintenance_cost": maint.aggregate(t=Sum("cost"))["t"] or ZERO,
        "by_category": _bars(sorted(by_cat.values(), key=lambda r: -r["value"])),
        "categories": AssetCategory.objects.count(),
    }


def leaves(start, end):
    from leaves.models import LeaveRequest, LeaveType
    qs = LeaveRequest.objects.filter(start_date__lte=end, end_date__gte=start)
    approved = qs.filter(status=LeaveRequest.Status.APPROVED)
    by_type = _bars([{"label": r["leave_type__name"], "value": r["d"], "n": r["n"]}
                     for r in approved.values("leave_type__name").annotate(d=Sum("days"), n=Count("id")).order_by("-d")])
    by_department = _bars([{"label": r["employee__department__name"] or gettext("No department"), "value": r["d"], "n": r["n"]}
                           for r in approved.values("employee__department__name")
                           .annotate(d=Sum("days"), n=Count("id")).order_by("-d")[:8]])
    return {"requests": qs.count(), "approved": approved.count(),
            "days": approved.aggregate(t=Sum("days"))["t"] or 0,
            "pending": qs.filter(status=LeaveRequest.Status.PENDING).count(),
            "rejected": qs.filter(status=LeaveRequest.Status.REJECTED).count(),
            "people": approved.values("employee").distinct().count(),
            "certificates_missing": qs.filter(certificate_status__in=["awaiting", "rejected"])
            .exclude(status__in=["rejected", "cancelled"]).count(),
            "by_type": by_type, "by_department": by_department, "types": LeaveType.objects.filter(is_active=True).count()}


def documents(start, end):
    from documents.models import AccessRequest, Category, Document, DocumentEvent, Folder
    added = Document.objects.filter(created_at__date__range=(start, end))
    cats = dict(Category.choices)
    by_category = _bars([{"label": cats.get(r["category"], r["category"]), "value": r["n"]}
                         for r in added.values("category").annotate(n=Count("id")).order_by("-n")])
    events = DocumentEvent.objects.filter(created_at__date__range=(start, end))
    return {"uploads": added.count(), "added": added.count(), "library": Document.objects.count(),
            "folders": Folder.objects.count(), "main_folders": Folder.objects.filter(parent__isnull=True).count(),
            "opened": events.filter(action__in=["viewed", "downloaded"]).count(),
            "granted": AccessRequest.objects.filter(status="approved", decided_at__date__range=(start, end)).count(), "by_category": by_category}


def people(start, end):
    from employees.models import Employee
    active = Employee.objects.filter(is_active=True)
    by_department = _bars([{"label": r["department__name"] or gettext("No department"), "value": r["n"]}
                           for r in active.values("department__name").annotate(n=Count("id")).order_by("-n")])
    return {"active": active.count(), "inactive": Employee.objects.filter(is_active=False).count(),
            "joined": Employee.objects.filter(date_joined__range=(start, end)).count(),
            "contracts_ending": active.filter(contract_end__range=(end, end + timedelta(days=90))).count(),
            "by_department": by_department}


def build(start, end):
    txns = ledger.transactions(max(end, timezone.localdate()))
    return {
        "finance": finance(start, end), "books": books(start, end, txns), "payroll": payroll(start, end),
        "requests": requests(start, end), "assets": assets(start, end), "leaves": leaves(start, end),
        "documents": documents(start, end), "people": people(start, end),
    }
