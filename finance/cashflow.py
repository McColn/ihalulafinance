"""The cash flow: money in (Income) and money out (Expense) side by side, with one set of
filters used by the page and by the Excel download."""
import calendar
from decimal import Decimal

from django.db.models import Q, Sum

from .models import Expense, Income
from django.utils.translation import gettext, gettext_lazy
from core.dates import month_name

FLOWS = [("all", gettext_lazy("All"), "trend"), ("in", gettext_lazy("Money in"), "download"), ("out", gettext_lazy("Expenses"), "upload")]


def allowed_flows(user):
    sees_in, sees_out = user.has_perm("finance.view_income"), user.has_perm("finance.view_expense")
    return [key for key, _label, _icon in FLOWS
            if (key == "all" and sees_in and sees_out) or (key == "in" and sees_in) or (key == "out" and sees_out)]


def can_view(user):
    return bool(allowed_flows(user))


def read_filters(request, default_flow="all"):
    f = {k: request.GET.get(k, "").strip() for k in ("flow", "year", "month", "category", "source", "method", "q")}
    flows = allowed_flows(request.user)
    if f["flow"] not in flows:
        f["flow"] = default_flow if default_flow in flows else flows[0]
    # A filter that only fits one side narrows the view to that side.
    if f["flow"] == "all":
        if f["source"] in Expense.Source.values or f["category"] in Expense.Category.values:
            f["flow"] = "out"
        elif f["method"] in Income.Method.values or f["category"] in Income.Category.values:
            f["flow"] = "in"
    return f


def querysets(f):
    """(incomes, expenses) for these filters; None for a side that is not shown."""
    incomes = Income.objects.select_related("created_by") if f["flow"] in ("all", "in") else None
    expenses = (Expense.objects.select_related("payroll", "payment_request")
                if f["flow"] in ("all", "out") else None)
    if f["year"].isdigit():
        incomes = incomes.filter(date__year=int(f["year"])) if incomes is not None else None
        expenses = expenses.filter(date__year=int(f["year"])) if expenses is not None else None
    if f["month"].isdigit():
        incomes = incomes.filter(date__month=int(f["month"])) if incomes is not None else None
        expenses = expenses.filter(date__month=int(f["month"])) if expenses is not None else None
    if incomes is not None:
        if f["category"] in Income.Category.values:
            incomes = incomes.filter(category=f["category"])
        if f["method"] in Income.Method.values:
            incomes = incomes.filter(method=f["method"])
        if f["q"]:
            incomes = incomes.filter(Q(title__icontains=f["q"]) | Q(received_from__icontains=f["q"])
                                     | Q(reference__icontains=f["q"]) | Q(account__icontains=f["q"]))
    if expenses is not None:
        if f["category"] in Expense.Category.values:
            expenses = expenses.filter(category=f["category"])
        if f["source"] in Expense.Source.values:
            expenses = expenses.filter(source=f["source"])
        if f["q"]:
            expenses = expenses.filter(Q(title__icontains=f["q"]) | Q(payee__icontains=f["q"])
                                       | Q(notes__icontains=f["q"]))
    return incomes, expenses


def rows(incomes, expenses):
    """One list, newest first: each row says which way the money went."""
    out = []
    for i in incomes if incomes is not None else []:
        out.append({"flow": "in", "date": i.date, "title": i.title, "category": i.get_category_display(),
                    "tone": i.tone, "party": i.received_from, "kind": i.get_method_display(), "kind_key": i.method,
                    "reference": i.reference, "account": i.account, "link": None, "income": i,
                    "amount": i.amount, "created": i.created_at})
    for e in expenses if expenses is not None else []:
        link = None
        if e.payroll_id:
            link = (e.payroll.label, e.payroll.get_absolute_url())
        elif e.payment_request_id:
            link = (e.payment_request.number, e.payment_request.get_absolute_url())
        out.append({"flow": "out", "date": e.date, "title": e.title, "category": e.get_category_display(),
                    "tone": e.tone, "party": e.payee, "kind": e.get_source_display(), "kind_key": e.source,
                    "reference": "", "account": "", "link": link, "income": None,
                    "amount": e.amount, "created": e.created_at})
    out.sort(key=lambda r: (r["date"], r["created"]), reverse=True)
    return out


def total(qs):
    return (qs.aggregate(t=Sum("amount"))["t"] or Decimal("0")) if qs is not None else Decimal("0")


def stats(f, incomes, expenses):
    money_in, money_out = total(incomes), total(expenses)
    n_in = incomes.count() if incomes is not None else 0
    n_out = expenses.count() if expenses is not None else 0
    plural = lambda n: gettext("{0} record{1}").format(n, 's' if n != 1 else '')
    if f["flow"] == "in":
        by = {r["method"]: r["t"] for r in incomes.values("method").annotate(t=Sum("amount"))}
        return [
            {"label": gettext("Money in"), "value": money_in, "icon": "download", "tone": "green", "note": plural(n_in)},
            {"label": gettext("Bank transfers"), "value": by.get("bank", 0), "icon": "building", "tone": "blue",
             "note": "into the company's bank accounts"},
            {"label": gettext("Mobile money"), "value": by.get("mobile", 0), "icon": "phone", "tone": "teal",
             "note": "M-Pesa, Tigo Pesa, Airtel Money…"},
            {"label": gettext("Cash & cheques"), "value": by.get("cash", 0) + by.get("cheque", 0), "icon": "banknote",
             "tone": "amber", "note": gettext("received by hand")},
        ]
    if f["flow"] == "out":
        by = {r["source"]: r["t"] for r in expenses.values("source").annotate(t=Sum("amount"))}
        return [
            {"label": gettext("Total expenses"), "value": money_out, "icon": "receipt", "tone": "violet", "note": plural(n_out)},
            {"label": gettext("Net salaries"), "value": by.get(Expense.Source.NET_PAY, 0), "icon": "check",
             "tone": "green", "note": "take-home paid to employees"},
            {"label": gettext("Employee deductions"), "value": by.get(Expense.Source.EMPLOYEE, 0), "icon": "minus",
             "tone": "rose", "note": "withheld, owed to TRA, NSSF, NHIF…"},
            {"label": gettext("Employer contributions"), "value": by.get(Expense.Source.EMPLOYER, 0),
             "icon": "building", "tone": "amber", "note": "NSSF, NHIF, SDL, WCF"},
        ]
    net = money_in - money_out
    return [
        {"label": gettext("Money in"), "value": money_in, "icon": "download", "tone": "green", "note": plural(n_in)},
        {"label": gettext("Money out (expenses)"), "value": money_out, "icon": "upload", "tone": "rose", "note": plural(n_out)},
        {"label": gettext("Net cash flow"), "value": net, "icon": "trend", "tone": "blue" if net >= 0 else "orange",
         "note": gettext("more came in than went out") if net >= 0 else gettext("more went out than came in")},
        {"label": gettext("Records"), "value": None, "count": n_in + n_out, "icon": "file", "tone": "slate",
         "note": gettext("money in and expenses")},
    ]


def monthly(incomes, expenses):
    """[(year, month, label, in, out, net)] oldest first: the summary sheet of the Excel file."""
    months = {}
    for qs, side in ((incomes, "in"), (expenses, "out")):
        if qs is None:
            continue
        for r in qs.values("date__year", "date__month").annotate(t=Sum("amount")):
            key = (r["date__year"], r["date__month"])
            months.setdefault(key, {"in": Decimal("0"), "out": Decimal("0")})[side] += r["t"] or 0
    return [(y, m, f"{month_name(m)} {y}", v["in"], v["out"], v["in"] - v["out"])
            for (y, m), v in sorted(months.items())]


def describe(f):
    """The filters in words, for the top of the Excel file."""
    words = [dict((k, label) for k, label, _ in FLOWS)[f["flow"]]]
    if f["year"]:
        words.append(f["year"])
    if f["month"].isdigit() and 1 <= int(f["month"]) <= 12:
        words.append(month_name(int(f["month"])))
    labels = dict(Income.Category.choices) | dict(Expense.Category.choices)
    if f["category"] in labels:
        words.append(str(labels[f["category"]]))
    if f["source"] in Expense.Source.values:
        words.append(str(Expense.Source(f["source"]).label))
    if f["method"] in Income.Method.values:
        words.append(str(Income.Method(f["method"]).label))
    if f["q"]:
        words.append(f"“{f['q']}”")
    return " · ".join(map(str, words))
