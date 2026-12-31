from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.decorators import perm_required
from core.models import CompanySettings
from employees.models import Department

from . import excel
from . import services as svc
from .forms import AdjustForm, LineForm, PeriodForm
from .models import ZERO, BudgetAdjustment, BudgetLine, BudgetPeriod, next_period, suggested_period
from django.utils.translation import gettext


def _need_budget_access(user):
    if not user.is_authenticated or not svc.can_open_budget(user):
        raise PermissionDenied


def _period(request):
    pk = request.GET.get("period", "")
    if pk.isdigit():
        return get_object_or_404(BudgetPeriod, pk=pk)
    return svc.default_period()


def _period_url(name, period, **extra):
    query = "&".join(f"{k}={v}" for k, v in {"period": period.pk if period else "", **extra}.items() if v != "")
    return reverse(name) + (f"?{query}" if query else "")


# ---------------------------------------------------------------- tracking (overview)
@login_required
def overview(request, line_form=None):
    """Planned, added, used, reserved and left: per item, per department and for the company."""
    _need_budget_access(request.user)
    user = request.user
    period = _period(request)
    periods = list(BudgetPeriod.objects.all())
    can_manage, can_adjust = user.has_perm(svc.MANAGE), user.has_perm(svc.ADJUST)
    ctx = {"period": period, "periods": periods, "can_manage": can_manage, "can_adjust": can_adjust}
    if period is None:
        if can_manage:
            start, end, name = suggested_period(CompanySettings.load())
            ctx["suggested"] = {"name": name, "start": start, "end": end}
        return render(request, "budgets/overview.html", ctx)

    base = svc.visible_lines(user, period)
    departments = Department.objects.filter(pk__in=base.values("department")).order_by("name")
    dept = request.GET.get("department", "")
    state = request.GET.get("state", "")
    q = request.GET.get("q", "").strip()
    qs = base
    if dept.isdigit():
        qs = qs.filter(department_id=dept)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(description__icontains=q) | Q(department__name__icontains=q))
    lines = list(svc.with_figures(qs))
    if state in ("finished", "low", "ok"):
        lines = [l for l in lines if l.state == state]
    all_lines = lines if not (dept or state or q) else list(svc.with_figures(base))

    if request.GET.get("export") == "xlsx":
        return excel.overview(period, svc.by_department(lines), svc.totals(lines), CompanySettings.load())

    if can_manage and line_form is None:
        edit = request.GET.get("edit", "")
        instance = get_object_or_404(BudgetLine, pk=edit, period=period) if edit.isdigit() else None
        add_for = request.GET.get("add_for", "") or dept
        line_form = LineForm(instance=instance, period=period,
                             initial={"department": add_for} if add_for.isdigit() and instance is None else None)
    ctx.update({
        "groups": svc.by_department(lines), "totals": svc.totals(all_lines), "shown": svc.totals(lines),
        "departments": departments, "dept": dept, "state": state, "q": q,
        "filtered": bool(dept or state or q),
        "line_form": line_form if can_manage else None,
        "editing": line_form.instance if line_form is not None and line_form.instance.pk else None,
        "open_form": bool(line_form is not None and (line_form.is_bound or line_form.instance.pk)),
        "adjust_form": AdjustForm() if can_adjust else None,
        "currency": CompanySettings.load().currency,
    })
    return render(request, "budgets/overview.html", ctx)


@require_POST
@perm_required(svc.MANAGE)
def line_save(request):
    period = get_object_or_404(BudgetPeriod, pk=request.GET.get("period") or 0)
    edit = request.GET.get("edit", "")
    instance = get_object_or_404(BudgetLine, pk=edit, period=period) if edit.isdigit() else None
    form = LineForm(request.POST, instance=instance, period=period)
    if form.is_valid():
        line = form.save()
        messages.success(request, gettext("Saved the budget item “{0}” for {1}.").format(line.name, line.department))
        return redirect(_period_url("budget_overview", period, department=request.GET.get("department", "")))
    request.method = "GET"  # show the page with the form open
    return overview(request, line_form=form)


@require_POST
@perm_required(svc.MANAGE)
def line_delete(request, pk):
    line = get_object_or_404(BudgetLine, pk=pk)
    if line.requests.exists() or line.adjustments.exists():
        messages.error(request, gettext("“{0}” has requests or fund changes recorded on it, so it cannot be deleted. Its history must stay.").format(line.name))
    else:
        line.delete()
        messages.success(request, gettext("Deleted the budget item “{0}” ({1}).").format(line.name, line.department))
    return redirect(_period_url("budget_overview", line.period))


# ---------------------------------------------------------------- one item
@login_required
def line_detail(request, pk, adjust_form=None):
    line = svc.line_with_figures(pk)
    if line is None:
        raise Http404
    user = request.user
    if not (user.has_perm(svc.VIEW) or line.department.head_id == user.pk):
        raise PermissionDenied
    from payments.models import PaymentRequest
    requests = (PaymentRequest.objects.filter(budget_line=line).exclude(status=PaymentRequest.Status.CANCELLED)
                .select_related("requested_by").order_by("-created_at"))
    cancelled = PaymentRequest.objects.filter(budget_line=line, status=PaymentRequest.Status.CANCELLED).count()
    can_adjust = user.has_perm(svc.ADJUST)
    return render(request, "budgets/line_detail.html", {
        "line": line, "requests": requests, "cancelled": cancelled,
        "adjustments": line.adjustments.select_related("created_by"),
        "can_adjust": can_adjust, "can_manage": user.has_perm(svc.MANAGE),
        "adjust_form": (adjust_form or AdjustForm()) if can_adjust else None,
        "open_adjust": adjust_form is not None or request.GET.get("adjust") == "1",
    })


@require_POST
@perm_required(svc.ADJUST)
def line_adjust(request, pk):
    line = get_object_or_404(BudgetLine, pk=pk)
    form = AdjustForm(request.POST)
    if form.is_valid():
        try:
            change = svc.adjust(line, request.user, form.signed_amount(), form.cleaned_data["reason"])
        except svc.BudgetError as error:
            form.add_error("amount", str(error))
        else:
            verb = gettext("Added") if change.amount > 0 else gettext("Removed")
            messages.success(request, gettext("{0} {1:,.2f} {2} “{3}” ({4}).").format(verb, abs(change.amount), 'to' if change.amount > 0 else 'from', line.name, line.department))
            back = request.POST.get("next", "")
            return redirect(back if back.startswith("/") and not back.startswith("//") else line.get_absolute_url())
    request.method = "GET"
    return line_detail(request, pk, adjust_form=form)


# ---------------------------------------------------------------- fund changes log
@login_required
def adjustments(request):
    _need_budget_access(request.user)
    period = _period(request)
    periods = list(BudgetPeriod.objects.all())
    qs = BudgetAdjustment.objects.none()
    departments = Department.objects.none()
    dept, kind = request.GET.get("department", ""), request.GET.get("kind", "")
    if period is not None:
        lines = svc.visible_lines(request.user, period)
        qs = (BudgetAdjustment.objects.filter(line__in=lines)
              .select_related("line", "line__department", "created_by"))
        departments = Department.objects.filter(pk__in=lines.values("department")).order_by("name")
        if dept.isdigit():
            qs = qs.filter(line__department_id=dept)
        if kind == "add":
            qs = qs.filter(amount__gt=0)
        elif kind == "reduce":
            qs = qs.filter(amount__lt=0)
    added = qs.filter(amount__gt=0).aggregate(t=Sum("amount"))["t"] or ZERO
    reduced = -(qs.filter(amount__lt=0).aggregate(t=Sum("amount"))["t"] or ZERO)
    rows = list(qs)
    if request.GET.get("export") == "xlsx" and period is not None:
        return excel.adjustments(period, rows, added, reduced, CompanySettings.load())
    return render(request, "budgets/adjustments.html", {
        "period": period, "periods": periods, "rows": rows, "added": added, "reduced": reduced,
        "net": added - reduced, "departments": departments, "dept": dept, "kind": kind,
        "items_changed": len({r.line_id for r in rows}),
    })


# ---------------------------------------------------------------- periods
@perm_required(svc.MANAGE)
def periods(request):
    edit = request.GET.get("edit", "")
    instance = get_object_or_404(BudgetPeriod, pk=edit) if edit.isdigit() else None
    company = CompanySettings.load()
    initial = None
    if instance is None:
        latest = BudgetPeriod.objects.order_by("-end_date").first()
        start, end, name = next_period(company, latest.end_date) if latest else suggested_period(company)
        initial = {"name": name, "start_date": start, "end_date": end, "copy_from": latest.pk if latest else None}
    form = PeriodForm(request.POST or None, instance=instance, initial=initial)
    if request.method == "POST" and form.is_valid():
        period = form.save(commit=False)
        if instance is None:
            period.created_by = request.user
        period.save()
        copied = 0
        source = form.cleaned_data.get("copy_from")
        if source:
            copied = svc.copy_lines(source, period)
        messages.success(request, gettext("Saved the budget period {0}.").format(period) +
                         (gettext(" {0} budget item{1} copied from {2}.").format(copied, 's' if copied != 1 else '', source) if copied else ""))
        return redirect(_period_url("budget_overview", period))
    rows = []
    for p in BudgetPeriod.objects.annotate(n=Count("lines")):
        figures = svc.totals(list(svc.with_figures(p.lines.all())))
        rows.append({"period": p, "t": figures})
    return render(request, "budgets/periods.html", {
        "rows": rows, "form": form, "editing": instance,
        "open_form": form.is_bound or instance is not None or request.GET.get("new") == "1",
        "company": company,
    })


@require_POST
@perm_required(svc.MANAGE)
def period_delete(request, pk):
    period = get_object_or_404(BudgetPeriod, pk=pk)
    if period.lines.filter(Q(requests__isnull=False) | Q(adjustments__isnull=False)).exists():
        messages.error(request, gettext("{0} has requests or fund changes on its items, so it cannot be deleted. Close it instead.").format(period))
    else:
        period.delete()
        messages.success(request, gettext("Deleted the budget period {0}.").format(period))
    return redirect("budget_periods")
