import calendar

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.exports import table_response
from core.decorators import perm_required
from core.models import CompanySettings
from employees.models import Employee

from . import payslip
from .disbursement import has_started
from .models import Payroll, PayrollAction, PayrollEntry
from .services import (NotPending, PayrollExists, approve_payroll, cancel_payroll, create_payroll, eligible_employees,
                       entry_for, expense_lines, live_payrolls, other_key, totals)
from django.utils.translation import gettext
from core.dates import month_abbr, month_name


def can_see_payrolls(user):
    return user.has_perm("payroll.view_payroll") or user.has_perm("payroll.approve_payroll")


def can_decide(user, payroll):
    """Final approval needs the approve permission, and (except for superusers) a different
    person from the one who submitted the payroll."""
    if not (payroll.is_pending and user.has_perm("payroll.approve_payroll")):
        return False
    return user.is_superuser or payroll.created_by_id != user.pk


def _months_ahead(year, month, n=1):
    index = year * 12 + month - 1 + n
    return index // 12, index % 12 + 1


def _latest_allowed():
    """Payroll can be made up to next month, never further ahead."""
    today = timezone.localdate()
    return _months_ahead(today.year, today.month, 1)


def _period(data):
    """(year, month) from the request, or None when missing or not allowed."""
    try:
        year, month = int(data.get("year", "")), int(data.get("month", ""))
    except ValueError:
        return None
    if not 1 <= month <= 12 or year < 2000 or (year, month) > _latest_allowed():
        return None
    return year, month


def _cards(t, currency):
    """The summary cards shown at the top of the preview and of a payroll."""
    return [
        {"key": "count", "label": gettext("Employees"), "value": t["count"], "icon": "users", "tone": "indigo",
         "note": "being paid", "plain": True},
        {"key": "gross", "label": gettext("Gross salaries"), "value": t["gross"], "icon": "wallet", "tone": "blue",
         "note": gettext("{0} before deductions").format(currency)},
        {"key": "total_deductions", "label": gettext("Employee deductions"), "value": t["total_deductions"],
         "icon": "minus", "tone": "rose", "note": "PAYE, NSSF, NHIF, HESLB, others"},
        {"key": "net", "label": gettext("Net pay"), "value": t["net"], "icon": "check", "tone": "green",
         "note": "take-home to employees"},
        {"key": "employer_total", "label": gettext("Employer contributions"), "value": t["employer_total"],
         "icon": "building", "tone": "amber", "note": "NSSF, NHIF, SDL, WCF"},
        {"key": "cost", "label": gettext("Total cost to company"), "value": t["cost"], "icon": "receipt", "tone": "violet",
         "note": "gross + employer contributions"},
    ]


@login_required
def payroll_list(request):
    if not can_see_payrolls(request.user):
        raise PermissionDenied
    every = list(Payroll.objects.select_related("created_by", "decided_by"))
    status = request.GET.get("status", "")
    if status not in Payroll.Status.values:
        status = ""
    payrolls = [p for p in every if p.status == status] if status else every
    approved = [p for p in every if p.is_approved]
    pending = [p for p in every if p.is_pending]
    year = timezone.localdate().year
    this_year = [p for p in approved if p.year == year]
    latest = approved[0] if approved else None
    stats = [
        {"label": gettext("Pending approval"), "value": len(pending), "icon": "clock", "tone": "amber", "plain": True,
         "note": gettext("{0:,.0f} net waiting").format(sum((p.total_net for p in pending))) if pending else gettext("Nothing waiting")},
        {"label": gettext("Latest approved net pay"), "value": latest.total_net if latest else 0, "icon": "check",
         "tone": "green", "note": latest.label if latest else gettext("No approved payroll yet")},
        {"label": gettext("Approved cost {0}").format(year), "value": sum(p.total_cost for p in this_year), "icon": "receipt",
         "tone": "violet", "note": gettext("{0} month{1} approved").format(len(this_year), 's' if len(this_year) != 1 else '')},
    ]
    tabs = [{"value": "", "label": gettext("All"), "count": len(every)}] + [
        {"value": value, "label": gettext("Pending") if value == "pending" else label,
         "count": sum(1 for p in every if p.status == value)}
        for value, label in Payroll.Status.choices
    ]
    if request.GET.get("export") == "xlsx":
        return table_response(CompanySettings.load(), gettext("Payroll history"), [
            (gettext("Month"), 18), (gettext("Employees"), 11), (gettext("Gross"), 18), (gettext("Deductions"), 18),
            (gettext("Net pay"), 18), (gettext("Employer contributions"), 18), (gettext("Total cost"), 18), (gettext("Status"), 16)],
            [(x.label, x.employee_count, x.total_gross, x.total_deductions, x.total_net, x.total_employer,
              x.total_cost, x.get_status_display()) for x in payrolls], "payroll-history")
    return render(request, "payroll/payroll_list.html", {
        "payrolls": payrolls, "stats": stats, "tabs": tabs, "status": status,
        "can_add": request.user.has_perm("payroll.add_payroll"),
        "can_delete": request.user.has_perm("payroll.delete_payroll"),
        "can_approve": request.user.has_perm("payroll.approve_payroll"),
    })


@perm_required("payroll.add_payroll")
def payroll_new(request):
    company = CompanySettings.load()
    data = request.POST if request.method == "POST" else request.GET
    period = _period(data)
    if period is None:
        return _pick_month(request, data)
    year, month = period
    done = live_payrolls().filter(year=year, month=month).first()
    if done:
        state = gettext("is waiting for approval") if done.is_pending else gettext("has already been approved")
        messages.info(request, gettext("The payroll for {0} {1}.").format(done.label, state))
        return redirect(done)

    if request.method == "POST":
        ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
        employees = list(eligible_employees().filter(pk__in=ids))
        try:
            payroll = create_payroll(year, month, employees, request.user, company)
        except PayrollExists:
            messages.error(request, gettext("There is already a payroll for {0} {1}.").format(month_name(month), year))
            return redirect("payroll_list")
        except ValueError as error:
            messages.error(request, str(error))
            return redirect(f"{reverse('payroll_new')}?year={year}&month={month}")
        messages.success(request, gettext("Payroll for {0} submitted for approval ({1} employee{2}). Once approved, its payments are prepared by the accountant and released by a director, which records the expenses.").format(payroll.label, payroll.employee_count, 's' if payroll.employee_count != 1 else ''))
        return redirect(payroll)

    rows = [entry_for(e, company) for e in eligible_employees()]
    for row in rows:
        row.other_map = {other_key(o["name"]): o["amount"] for o in row.other_deductions}
    payable = [r for r in rows if r.net >= 0]
    t = totals(payable)
    missing = Employee.objects.filter(is_active=True).exclude(gross_salary__gt=0).count()
    return render(request, "payroll/payroll_preview.html", {
        "year": year, "month": month, "label": f"{month_name(month)} {year}",
        "pay_date": Payroll.last_day(year, month), "rows": rows, "totals": t,
        "cards": _cards(t, company.currency), "expenses": expense_lines(payable),
        "missing_salary": missing, "blocked": len(rows) - len(payable),
    })


def _pick_month(request, data):
    today = timezone.localdate()
    latest = _latest_allowed()
    try:
        year = int(data.get("year", today.year))
    except ValueError:
        year = today.year
    year = max(2000, min(year, latest[0]))
    done = {p.month: p for p in live_payrolls().filter(year=year)}
    months = []
    for m in range(1, 13):
        payroll = done.get(m)
        months.append({
            "number": m, "name": month_name(m), "short": month_abbr(m),
            "payroll": payroll, "future": (year, m) > latest,
            "current": (year, m) == (today.year, today.month),
        })
    open_months = [m for m in months if not m["payroll"] and not m["future"]]
    suggested = next((m for m in open_months if (year, m["number"]) >= (today.year, today.month)),
                     open_months[-1] if open_months else None)
    first_year = min([p.year for p in Payroll.objects.all()] + [today.year - 1])
    return render(request, "payroll/payroll_pick.html", {
        "year": year, "years": list(range(latest[0], first_year - 1, -1)), "months": months,
        "suggested": suggested["number"] if suggested else None,
        "eligible": eligible_employees().count(),
    })


@login_required
def payroll_detail(request, pk):
    if not can_see_payrolls(request.user):
        raise PermissionDenied
    payroll = get_object_or_404(Payroll.objects.select_related("created_by", "decided_by"), pk=pk)
    entries = list(payroll.entries.select_related("employee"))
    t = {"count": payroll.employee_count, "gross": payroll.total_gross,
         "total_deductions": payroll.total_deductions, "net": payroll.total_net,
         "employer_total": payroll.total_employer, "cost": payroll.total_cost}
    payments = list(payroll.payments.all())
    recorded = list(payroll.expenses.all())
    if payroll.is_approved and payments:
        # Each line is recorded when its payment is released with the director's SMS code.
        from .disbursement import TEST, expense_keys
        done = {e.title.removeprefix(TEST) for e in recorded}
        status = {k: p for p in payments for k in expense_keys(p.key)}
        expenses = []
        for line in expense_lines(entries):
            if line["amount"]:
                payment = status.get(line["key"])
                expenses.append(type("Line", (), dict(
                    line, short_title=line["title"], recorded=f"{line['title']} · {payroll.label}" in done,
                    payment=payment)))
    elif payroll.is_approved:  # approved before payments existed: recorded at approval
        expenses = recorded
        for e in expenses:
            e.short_title = e.title.removesuffix(f" · {payroll.label}")
            e.source_label = e.get_source_display()
            e.recorded = True
    else:  # what the payments will record
        expenses = [type("Line", (), dict(line, short_title=line["title"]))
                    for line in expense_lines(entries) if line["amount"]]
    if request.GET.get("export") == "xlsx":
        money = ["gross", "nssf", "paye", "heslb", "nhif", "other_total", "total_deductions", "net", "employer_total"]
        rows = [(e.employee_no, e.full_name, e.department, *(getattr(e, f) for f in money)) for e in entries]
        rows.append(("", gettext("Total"), "", *(sum((getattr(e, f) for e in entries), 0) for f in money)))
        return table_response(CompanySettings.load(), gettext("Payroll {0}").format(payroll.label), [
            (gettext("Employee ID"), 12), (gettext("Employee"), 24), (gettext("Department"), 16), (gettext("Gross"), 15),
            ("NSSF", 13), ("PAYE", 13), ("HESLB", 12), ("NHIF", 12), (gettext("Other"), 12), (gettext("Deductions"), 15),
            (gettext("Net pay"), 15), (gettext("Employer"), 14)], rows,
            f"payroll-{payroll.year}-{payroll.month:02d}", payroll.get_status_display())
    return render(request, "payroll/payroll_detail.html", {
        "payroll": payroll, "entries": entries, "sums": totals(entries), "cards": _cards(t, payroll.currency),
        "expenses": expenses, "expense_total": sum((e.amount for e in expenses), 0),
        "recorded_total": sum((e.amount for e in recorded if e.payee != "Snippe"), 0),
        "actions": payroll.actions.select_related("by"),
        "payments": payments,
        "can_open_payments": request.user.has_perm("payments.process_payment")
                             or request.user.has_perm("payroll.disburse_payroll")
                             or request.user.has_perm("payroll.view_payroll"),
        "deletable": not has_started(payroll),
        "can_decide": can_decide(request.user, payroll),
        "own_submission": payroll.is_pending and request.user.has_perm("payroll.approve_payroll")
                          and not can_decide(request.user, payroll),
        "can_delete": request.user.has_perm("payroll.delete_payroll"),
        "can_view_expenses": request.user.has_perm("finance.view_expense"),
        "can_download": request.user.has_perm("payroll.view_payroll"),
    })


@require_POST
@perm_required("payroll.approve_payroll")
def payroll_approve(request, pk):
    payroll = get_object_or_404(Payroll, pk=pk)
    if not can_decide(request.user, payroll):
        messages.error(request, _cannot_decide(request.user, payroll))
        return redirect(payroll)
    try:
        payroll = approve_payroll(payroll, request.user, request.POST.get("note", ""))
    except NotPending:
        messages.error(request, gettext("The {0} payroll was already decided by someone else.").format(payroll.label))
        return redirect(payroll)
    messages.success(request, gettext("Payroll for {0} approved: the payslips are now available to employees and {1} payments wait for payment initiation. Each is recorded as an expense when a director releases it with the SMS code.").format(payroll.label, payroll.payments.count()))
    return redirect(_next(request, payroll))


@require_POST
@perm_required("payroll.approve_payroll")
def payroll_cancel(request, pk):
    payroll = get_object_or_404(Payroll, pk=pk)
    if not can_decide(request.user, payroll):
        messages.error(request, _cannot_decide(request.user, payroll))
        return redirect(payroll)
    try:
        payroll = cancel_payroll(payroll, request.user, request.POST.get("note", ""))
    except ValueError as error:
        messages.error(request, str(error))
        return redirect(payroll)
    except NotPending:
        messages.error(request, gettext("The {0} payroll was already decided by someone else.").format(payroll.label))
        return redirect(payroll)
    messages.success(request, gettext("Payroll for {0} cancelled. Nothing was recorded, and the month can be run again.").format(payroll.label))
    return redirect(_next(request, payroll))


def _cannot_decide(user, payroll):
    if not payroll.is_pending:
        return gettext("The {0} payroll has already been {1}.").format(payroll.label, payroll.get_status_display().lower())
    return gettext("You submitted this payroll, so someone else must approve or cancel it.")


def _next(request, payroll):
    target = request.POST.get("next", "")
    return target if target.startswith("/") and not target.startswith("//") else payroll.get_absolute_url()


@login_required
def approvals(request):
    """Payroll approvals live on the one Approvals page now."""
    return redirect(reverse("approvals") + "?kind=payroll")


@require_POST
@perm_required("payroll.delete_payroll")
def payroll_delete(request, pk):
    payroll = get_object_or_404(Payroll, pk=pk)
    label = payroll.label
    if has_started(payroll):
        messages.error(request, gettext("Payments of the {0} payroll have been sent for approval or disbursed, so it cannot be deleted.").format(label))
        return redirect(payroll)
    payroll.delete()  # its entries and expense records go with it
    messages.success(request, gettext("The payroll for {0} and its expense records have been deleted.").format(label))
    return redirect("payroll_list")


def _pdf(content, filename, inline=False):
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'{"inline" if inline else "attachment"}; filename="{filename}"'
    return response


@login_required
def payslip_pdf(request, pk):
    """One employee's payslip. Employees can download their own; payroll staff any."""
    entry = get_object_or_404(PayrollEntry.objects.select_related("payroll"), pk=pk)
    if not request.user.has_perm("payroll.view_payroll"):
        if entry.employee_id != request.user.pk:
            raise PermissionDenied
        if not entry.payroll.is_approved:
            raise Http404(gettext("This payslip is not available yet."))
    p = entry.payroll
    name = entry.employee_no or f"entry-{entry.pk}"
    return _pdf(payslip.render([entry], CompanySettings.load()), f"payslip-{name}-{p.year}-{p.month:02d}.pdf",
                inline=request.GET.get("view") == "1")


@perm_required("payroll.view_payroll")
def payroll_payslips_pdf(request, pk):
    """Every payslip of a payroll in one PDF, one page each."""
    payroll = get_object_or_404(Payroll, pk=pk)
    entries = list(payroll.entries.select_related("payroll"))
    if not entries:
        messages.error(request, gettext("This payroll has no payslips."))
        return redirect(payroll)
    return _pdf(payslip.render(entries, CompanySettings.load()),
                f"payslips-{payroll.year}-{payroll.month:02d}.pdf")


def payslips_for(employee, user, limit=None):
    """An employee's payslips, newest first, if the user may see them; else None."""
    if not (employee.pk == user.pk or user.has_perm("payroll.view_payroll")):
        return None
    qs = (employee.payslips.filter(payroll__status=Payroll.Status.APPROVED).select_related("payroll")
          .order_by("-payroll__year", "-payroll__month"))
    return qs[:limit] if limit else qs



DEDUCTION_TONES = {"NSSF": "indigo", "PAYE": "rose", "HESLB": "amber", "NHIF": "teal"}
OTHER_TONES = ["violet", "blue", "orange", "slate"]


def _slip_lines(entry):
    """The payslip's deductions with a colour and a share of gross, for the bar and the table."""
    lines, others = [], 0
    for name, basis, amount in entry.deduction_lines():
        tone = DEDUCTION_TONES.get(name)
        if tone is None:
            tone, others = OTHER_TONES[others % len(OTHER_TONES)], others + 1
        share = float(amount / entry.gross * 100) if entry.gross else 0.0
        lines.append({"name": name, "basis": basis, "amount": amount, "tone": tone, "share": share,
                      "statutory": name in DEDUCTION_TONES})
    return lines


@login_required
def my_payslips(request):
    """The signed-in employee's own pay: the latest payslip by default, or all of them."""
    slips = list(request.user.payslips.filter(payroll__status=Payroll.Status.APPROVED)
                 .select_related("payroll").order_by("-payroll__year", "-payroll__month"))
    show_all = request.GET.get("show") == "all"
    context = {"slips": slips, "show_all": show_all}
    if show_all:
        year = timezone.localdate().year
        this_year = [e for e in slips if e.payroll.year == year]
        context["year"] = year
        context["ytd"] = {
            "count": len(this_year),
            "gross": sum((e.gross for e in this_year), 0),
            "deductions": sum((e.total_deductions for e in this_year), 0),
            "net": sum((e.net for e in this_year), 0),
            "paye": sum((e.paye for e in this_year), 0),
        }
        years = {}
        for e in slips:
            years.setdefault(e.payroll.year, []).append(e)
        context["years"] = [{"year": y, "slips": items, "net": sum((e.net for e in items), 0)}
                            for y, items in years.items()]
    elif slips:
        wanted = request.GET.get("slip", "")
        index = next((i for i, e in enumerate(slips) if str(e.pk) == wanted), 0)
        if wanted and str(slips[index].pk) != wanted:
            raise Http404(gettext("No such payslip."))
        slip = slips[index]
        lines = _slip_lines(slip)
        context.update({
            "slip": slip, "is_latest": index == 0,
            "newer": slips[index - 1] if index > 0 else None,
            "older": slips[index + 1] if index + 1 < len(slips) else None,
            "lines": lines,
            "statutory": [x for x in lines if x["statutory"]],
            "others": [x for x in lines if not x["statutory"]],
            "net_share": max(0.0, float(slip.net / slip.gross * 100)) if slip.gross else 0.0,
            "total_share": float(slip.total_deductions / slip.gross * 100) if slip.gross else 0.0,
            "contributions": [x for x in slip.employer_lines() if x[0].startswith(("NSSF", "NHIF"))],
        })
        context["contributions_total"] = sum((x[2] for x in context["contributions"]), 0)
    return render(request, "payroll/my_payslips.html", context)
