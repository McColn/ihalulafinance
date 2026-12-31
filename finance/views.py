import calendar
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.decorators import perm_required
from payments import snippe

from . import cashflow, collect
from .excel import cash_flow_workbook
from .forms import CollectForm, IncomeForm
from .models import Collection, Expense, Income
from django.utils.translation import gettext
from core.dates import month_name


PAGES = {"all": "cash_flow", "in": "income_list", "out": "expense_list"}


def _cash_flow(request, default_flow, page):
    if not cashflow.can_view(request.user):
        raise PermissionDenied
    f = cashflow.read_filters(request, default_flow)
    incomes, expenses = cashflow.querysets(f)
    rows = cashflow.rows(incomes, expenses)
    flows = cashflow.allowed_flows(request.user)
    # Switching between All / Money in / Expenses keeps the period and the search.
    keep = urlencode({k: f[k] for k in ("year", "month", "q") if f[k]})
    keep = f"?{keep}" if keep else ""
    if f["flow"] == "in":
        categories = [(gettext("Money in"), Income.Category.choices)]
    elif f["flow"] == "out":
        categories = [(gettext("Expenses"), Expense.Category.choices)]
    else:
        categories = [(gettext("Money in"), Income.Category.choices), (gettext("Expenses"), Expense.Category.choices)]
    years = sorted({d.year for d in Expense.objects.dates("date", "year")}
                   | {d.year for d in Income.objects.dates("date", "year")}, reverse=True)
    return render(request, "finance/cash_flow.html", {
        "page": page, "f": f, "rows": rows, "stats": cashflow.stats(f, incomes, expenses),
        "expenses": expenses if expenses is not None else Expense.objects.none(),
        "incomes": incomes if incomes is not None else Income.objects.none(),
        "total_in": cashflow.total(incomes), "total_out": cashflow.total(expenses),
        "flows": [{"key": k, "label": label, "icon": icon, "url": reverse(PAGES[k]) + keep}
                  for k, label, icon in cashflow.FLOWS if k in flows],
        "export_query": urlencode({k: v for k, v in f.items() if v}),
        "years": years, "months": [(i, month_name(i)) for i in range(1, 13)],
        "categories": categories, "sources": Expense.Source.choices, "methods": Income.Method.choices,
        "filtered": any(v for k, v in f.items() if k != "flow"),
        "can_add": request.user.has_perm("finance.add_income"),
        "can_edit": request.user.has_perm("finance.change_income"),
    })


@login_required
def cash_flow(request):
    return _cash_flow(request, "all", "cash_flow")


@perm_required("finance.view_expense")
def expense_list(request):
    """The old Expenses page: the cash flow showing expenses only."""
    return _cash_flow(request, "out", "expense_list")


@perm_required("finance.view_income")
def income_list(request):
    return _cash_flow(request, "in", "income_list")


@login_required
def cash_flow_export(request):
    if not cashflow.can_view(request.user):
        raise PermissionDenied
    f = cashflow.read_filters(request, request.GET.get("flow") or "all")
    incomes, expenses = cashflow.querysets(f)
    return cash_flow_workbook(cashflow.rows(incomes, expenses), cashflow.monthly(incomes, expenses),
                              cashflow.describe(f), incomes is not None, expenses is not None)


@perm_required("finance.add_income")
def income_add(request):
    return _income_form(request, Income())


@perm_required("finance.change_income")
def income_edit(request, pk):
    return _income_form(request, get_object_or_404(Income, pk=pk))


def _income_form(request, income):
    form = IncomeForm(request.POST or None, request.FILES or None, instance=income)
    if request.method == "POST" and form.is_valid():
        new = income.pk is None
        income = form.save(commit=False)
        if new:
            income.created_by = request.user
        if request.POST.get("remove_attachment") and not request.FILES.get("attachment"):
            income.attachment = ""
        income.save()
        cur = income.amount
        if new:
            messages.success(request, gettext("Money in recorded: {0:,.0f} from {1}.").format(cur, income.received_from))
            if request.POST.get("another"):
                return redirect("income_add")
        else:
            messages.success(request, gettext("“{0}” was updated.").format(income.title))
        return redirect(reverse("income_list"))
    return render(request, "finance/income_form.html", {
        "form": form, "income": income if income.pk else None,
        "can_delete": income.pk and request.user.has_perm("finance.delete_income"),
    })


@perm_required("finance.add_income")
def income_collect(request):
    """Ask a customer's phone for money with Snippe. `?again=<pk>` copies one that was not paid."""
    initial = None
    again = request.GET.get("again", "")
    if again.isdigit():
        old = get_object_or_404(Collection, pk=again)
        initial = {f: getattr(old, f) for f in CollectForm.Meta.fields}
    form = CollectForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        item = collect.start(form.save(commit=False), request.user)
        if item.is_open:
            messages.info(request, gettext("{0} was asked to pay {1:,.0f}. They type their PIN on their phone.").format(item.customer, item.amount))
        return redirect("income_collection", item.pk)
    return render(request, "finance/collect_form.html", {
        "form": form, "problem": snippe.problem(), "sandbox": not snippe.is_live(),
        "recent": Collection.objects.select_related("created_by")[:20],
    })


@perm_required("finance.add_income")
def income_collection(request, pk):
    """One collection. The page asks by itself how it went (GET with fetch); the button does too (POST)."""
    item = get_object_or_404(Collection.objects.select_related("created_by", "income"), pk=pk)
    asking = request.headers.get("x-requested-with") == "fetch"
    error = ""
    recent = item.checked_at and timezone.now() - item.checked_at < timedelta(seconds=4)
    if (asking and item.is_open or request.method == "POST") and not recent:
        try:
            item = collect.check(item)
        except snippe.SnippeError as problem:
            error = str(problem)
    if asking:
        return JsonResponse({"status": "sending" if item.is_open else item.status})
    if request.method == "POST":
        if error:
            messages.error(request, error)
        else:
            messages.info(request, gettext("Snippe: {0}").format(item.get_status_display()))
        return redirect("income_collection", item.pk)
    return render(request, "finance/collection.html", {"item": item})


@require_POST
@perm_required("finance.delete_income")
def income_delete(request, pk):
    income = get_object_or_404(Income, pk=pk)
    title = income.title
    income.delete()
    messages.success(request, gettext("“{0}” was deleted from money in.").format(title))
    return redirect("income_list")
