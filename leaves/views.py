import calendar
from datetime import date, timedelta
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Max, Q, Sum
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.exports import table_response
from core.decorators import perm_required
from core.models import CompanySettings
from employees.models import Department, Employee

from . import services as flow
from .certificate import certificate_pdf
from .forms import (AdjustForm, ApplyForForm, ApplyForm, ApproveForm, CertificateForm, CheckForm, FlowStepForm,
                    HolidayForm, LeaveTypeForm, ReasonForm)
from .models import LeaveAdjustment, LeaveFlowStep, LeaveRequest, LeaveStep, LeaveType, PublicHoliday
from django.utils.translation import gettext
from core.dates import month_name

Status, Cert = LeaveRequest.Status, LeaveRequest.Certificate
PER_PAGE = 25


def _year(request):
    y = request.GET.get("year", "")
    return int(y) if y.isdigit() and 2000 <= int(y) <= 2100 else timezone.localdate().year


def _years(employee=None):
    qs = LeaveRequest.objects.all() if employee is None else LeaveRequest.objects.filter(employee=employee)
    years = {d.year for d in qs.dates("start_date", "year")} | {timezone.localdate().year}
    return sorted(years, reverse=True)


# ================================================================ my leaves
def year_requests(qs, year):
    """A year's requests; for the current year also open and approved leave already booked in later years."""
    q = Q(start_date__year=year)
    if year == timezone.localdate().year:
        q |= Q(start_date__year__gt=year, status__in=[Status.PENDING, Status.APPROVED])
    return qs.filter(q)


@login_required
def my_leaves(request, form=None):
    user = request.user
    year = _year(request)
    types = flow.types_for(user)
    requests = list(year_requests(LeaveRequest.objects.filter(employee=user), year)
                    .select_related("leave_type", "requested_type", "step"))
    return render(request, "leaves/my_leaves.html", {
        "year": year, "years": _years(user), "balances": flow.balances(user, year), "requests": requests,
        "form": form or ApplyForm(employee=user, types=types), "open_apply": form is not None
        or request.GET.get("apply") == "1", "types_json": _types_json(user, year, types),
        "missing": flow.certificates_to_upload(user).count(), "flow_steps": _flow_preview(user),
        "ahead": sum(1 for r in requests if r.start_date.year > year),
        "away_today": next((r for r in requests if r.is_current), None), "holidays_json": _holidays_json(),
    })


def _holidays_json():
    """Holiday dates for the apply form's live day count (last year to next year)."""
    y = timezone.localdate().year
    return [d.isoformat() for d in flow.holidays_between(date(y - 1, 1, 1),
                                                          date(y + 1, 12, 31))]


def _types_json(employee, year, types):
    """What the apply form shows while choosing: days left per type and how they are counted."""
    out = {}
    for t in types:
        b = flow.balance(employee, t, year)
        out[t.pk] = {"available": float(b["available"]) if b["available"] is not None else None,
                     "count": t.count, "certificate": t.certificate_label if t.needs_certificate else "",
                     "backdated": t.allow_backdated, "notice": t.notice_days}
    return out


def _flow_preview(employee):
    """Who the request would go to, step by step, for this employee."""
    steps, after = [], 0
    while True:
        step, people = flow.next_step(employee, after)
        if step is None:
            break
        steps.append({"title": step.title, "people": [p for p, _ in people]})
        after = step.order
    if not steps:
        steps.append({"title": "HR", "people": [p for p, _ in flow.approvers(None, employee)][:3]})
    return steps


@require_POST
@login_required
def leave_apply(request):
    user = request.user
    form = ApplyForm(request.POST, request.FILES, employee=user, types=flow.types_for(user))
    if not form.is_valid():
        return my_leaves(request, form=form)
    d = form.cleaned_data
    try:
        req = flow.apply(user, d["leave_type"], d["start"], d["end"], d["reason"], d["contact"], d["handover_to"],
                         d["attachment"])
    except flow.NotAllowed as error:
        form.add_error(None, str(error))
        return my_leaves(request, form=form)
    short = flow.shortage(user, req.leave_type, req.days, req.start_date.year, exclude=req)
    text = gettext("{0}: {1:g} days of {2} sent for approval.").format(req.number, req.days, req.leave_type.name.lower())
    if short:
        text += (gettext(" You have {0:g} day{1} more than are left; your approver may count it against another leave type.").format(short, 's' if short != 1 else ''))
    if req.leave_type.needs_certificate:
        text += gettext(" Download the {0} form, have it signed and upload it.").format(req.leave_type.certificate_label.lower())
    messages.success(request, text)
    return redirect(req)


@perm_required("leaves.manage_leaves")
def leave_record(request):
    """HR records a leave for an employee; it then follows the normal approval flow."""
    employee = None
    pick = request.POST.get("employee") or request.GET.get("employee")
    if pick and str(pick).isdigit():
        employee = Employee.objects.filter(pk=pick).first()
    form = ApplyForForm(request.POST or None, request.FILES or None, employee=employee or request.user,
                        types=LeaveType.objects.filter(is_active=True), initial={"employee": pick})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            req = flow.apply(d["employee"], d["leave_type"], d["start"], d["end"], d["reason"], d["contact"],
                             d["handover_to"], d["attachment"], by=request.user)
            messages.success(request, gettext("{0} recorded for {1} and sent for approval.").format(req.number, d['employee'].full_name))
            return redirect(req)
        except flow.NotAllowed as error:
            form.add_error(None, str(error))
    types = LeaveType.objects.filter(is_active=True)
    return render(request, "leaves/record.html", {
        "form": form, "holidays_json": _holidays_json(),
        "types_json": {t.pk: {"available": None, "count": t.count, "backdated": True, "notice": 0,
                              "certificate": t.certificate_label if t.needs_certificate else ""} for t in types}})


# ================================================================ one request
def _get(request, pk):
    req = get_object_or_404(LeaveRequest.objects.select_related(
        "employee", "employee__department", "employee__manager", "leave_type", "requested_type", "step",
        "handover_to", "decided_by", "certificate_checked_by"), pk=pk)
    if not flow.can_see(request.user, req):
        raise PermissionDenied
    return req


@login_required
def leave_detail(request, pk, forms=None):
    req = _get(request, pk)
    user, forms = request.user, forms or {}
    year = req.start_date.year
    can_act = flow.can_act(user, req)
    types = flow.types_for(req.employee)
    ctx = {
        "req": req, "steps": req.steps.select_related("author", "acting_for"),
        "waiting": flow.waiting_on(req), "step_title": flow.step_title(req) if req.is_open else "",
        "is_final": req.is_open and flow.is_final(req), "can_act": can_act,
        "can_cancel": flow.can_cancel(user, req), "is_me": user.pk == req.employee_id,
        "can_upload": flow.can_upload_certificate(user, req), "can_check": flow.can_check_certificate(user, req),
        "show_balances": can_act or user.pk == req.employee_id or user.has_perm("leaves.view_all_leaves"),
        "balances": flow.balances(req.employee, year), "open": forms.get("open", ""),
        "short": flow.shortage(req.employee, req.leave_type, req.days, year, exclude=req) if req.is_open else 0,
        "holidays": flow.holidays_between(req.start_date, req.end_date),
    }
    if can_act:
        ctx["approve_form"] = forms.get("approve") or ApproveForm(req=req, types=types)
        ctx["reject_form"] = forms.get("reject") or ReasonForm()
    if ctx["can_cancel"]:
        ctx["cancel_form"] = forms.get("cancel") or ReasonForm()
    if ctx["can_upload"]:
        ctx["certificate_form"] = forms.get("certificate") or CertificateForm()
    if ctx["can_check"]:
        ctx["check_form"] = forms.get("check") or CheckForm()
    return render(request, "leaves/leave_detail.html", ctx)


ACTIONS = {"approve": None, "reject": ReasonForm, "cancel": ReasonForm, "certificate": CertificateForm,
           "check": CheckForm}


@require_POST
@login_required
def leave_act(request, pk, action):
    req = _get(request, pk)
    user = request.user
    if action not in ACTIONS:
        raise Http404
    if action == "approve":
        form = ApproveForm(request.POST, req=req, types=flow.types_for(req.employee))
    else:
        form = ACTIONS[action](request.POST, request.FILES)
    if action == "cancel":
        form.fields["reason"].required = False
    if not form.is_valid():
        messages.error(request, gettext("Please correct the highlighted fields."))
        return leave_detail(request, pk, forms={action: form, "open": action})
    d = form.cleaned_data
    nxt = request.POST.get("next", "")
    try:
        if action == "approve":
            req = flow.approve(req, user, d["note"], d["leave_type"])
            if req.status == Status.APPROVED:
                messages.success(request, gettext("{0} approved: {1}, {2:g} days of {3}.").format(req.number, req.employee.full_name, req.days, req.leave_type.name.lower()))
            else:
                messages.success(request, gettext("{0} approved and passed on to {1}.").format(req.number, flow.step_title(req)))
        elif action == "reject":
            flow.reject(req, user, d["reason"])
            messages.success(request, gettext("{0} was rejected. {1} has been told why.").format(req.number, req.employee.full_name))
        elif action == "cancel":
            flow.cancel(req, user, d["reason"])
            messages.success(request, gettext("{0} was cancelled and its days given back.").format(req.number))
        elif action == "certificate":
            flow.upload_certificate(req, user, d["certificate"], d["note"])
            messages.success(request, gettext("Certificate uploaded. HR will verify it."))
        else:
            flow.check_certificate(req, user, d["verdict"] == "ok", d["note"])
            messages.success(request, gettext("Certificate verified.") if d["verdict"] == "ok"
                             else "Certificate not accepted; the employee was asked to upload it again.")
    except flow.NotAllowed as error:
        messages.error(request, str(error))
        if not nxt:
            return leave_detail(request, pk, forms={action: form, "open": action})
    if nxt.startswith("/") and not nxt.startswith("//"):
        return redirect(nxt)
    return redirect(req)


@login_required
def leave_form_pdf(request, pk):
    req = _get(request, pk)
    if not req.leave_type.needs_certificate:
        raise Http404
    response = HttpResponse(certificate_pdf(req, CompanySettings.load()), content_type="application/pdf")
    disposition = "inline" if request.GET.get("view") == "1" else "attachment"
    response["Content-Disposition"] = f'{disposition}; filename="{req.number}-certificate-form.pdf"'
    return response


@login_required
def leave_file(request, pk, kind):
    req = _get(request, pk)
    file = req.certificate if kind == "certificate" else req.attachment if kind == "attachment" else None
    if not file:
        raise Http404
    return FileResponse(file.open("rb"), as_attachment=request.GET.get("view") != "1",
                        filename=f"{req.number}-{kind}{file.name[file.name.rfind('.'):]}")


# ================================================================ approvals
@login_required
def leave_approvals(request):
    user = request.user
    waiting = flow.inbox(user)
    for r in waiting:
        r.short = flow.shortage(r.employee, r.leave_type, r.days, r.start_date.year, exclude=r)
        r.is_final = flow.is_final(r)
        r.acting_for = flow.acting_for(user, r)
        r.away_same_time = flow.away_on(r.start_date).exclude(employee=r.employee).filter(
            employee__department_id=r.employee.department_id).count() if r.employee.department_id else 0
    decided = (LeaveRequest.objects.filter(steps__author=user, steps__action__in=[
        LeaveStep.Action.FORWARDED, LeaveStep.Action.APPROVED, LeaveStep.Action.REJECTED])
        .exclude(employee=user).select_related("employee", "leave_type").distinct().order_by("-updated_at")[:30])
    return render(request, "leaves/approvals.html", {"waiting": waiting, "decided": decided})


# ================================================================ calendar
@login_required
def leave_calendar(request):
    """A month grid of who is away each day. HR sees everyone and the leave types; others see their
    department (and the people they supervise) as "on leave", without the type."""
    user, today = request.user, timezone.localdate()
    full = user.has_perm("leaves.view_all_leaves") or user.has_perm("leaves.manage_leaves")
    m = request.GET.get("month", "")
    try:
        year, month = (int(x) for x in m.split("-"))
        first = date(year, month, 1)
    except (ValueError, TypeError):
        first = today.replace(day=1)
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    grid_start, grid_end = weeks[0][0], weeks[-1][-1]
    month_end = date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])

    f = {k: request.GET.get(k, "").strip() for k in ("department", "type", "q")}
    f["pending"] = full and request.GET.get("pending") == "1"
    statuses = [Status.APPROVED, Status.PENDING] if f["pending"] else [Status.APPROVED]
    qs = (LeaveRequest.objects.filter(start_date__lte=grid_end, end_date__gte=grid_start)
          .filter(Q(status__in=statuses) | Q(employee=user, status=Status.PENDING))
          .select_related("employee", "employee__department", "leave_type").order_by("start_date", "employee__first_name"))
    if full:
        if f["department"].isdigit():
            qs = qs.filter(employee__department_id=int(f["department"]))
        if f["type"].isdigit():
            qs = qs.filter(leave_type_id=int(f["type"]))
        if f["q"]:
            qs = qs.filter(Q(employee__first_name__icontains=f["q"]) | Q(employee__last_name__icontains=f["q"]))
    else:
        scope = Q(employee=user) | Q(employee__manager=user)
        if user.department_id:
            scope |= Q(employee__department_id=user.department_id)
        heads = list(Department.objects.filter(head=user).values_list("pk", flat=True))
        if heads:
            scope |= Q(employee__department_id__in=heads)
        qs = qs.filter(scope)
    leaves = list(qs)
    for r in leaves:
        r.mine = r.employee_id == user.pk
        r.show_type = full or r.mine
        r.can_open = full or r.mine

    holidays = flow.holidays_between(grid_start, grid_end)
    busiest = (0, None)
    grid = []
    for week in weeks:
        row = []
        for day in week:
            away = [r for r in leaves if r.start_date <= day <= r.end_date]
            if day.month == first.month and len([r for r in away if r.status == Status.APPROVED]) > busiest[0]:
                busiest = (len([r for r in away if r.status == Status.APPROVED]), day)
            row.append({"date": day, "away": away, "in_month": day.month == first.month, "today": day == today,
                        "weekend": day.weekday() >= 5, "holiday": holidays.get(day, "")})
        grid.append(row)

    people = {}
    for r in leaves:
        if r.end_date < first or r.start_date > month_end:
            continue
        p = people.setdefault(r.employee_id, {"employee": r.employee, "leaves": [], "days": 0})
        p["leaves"].append(r)
        start, end = max(r.start_date, first), min(r.end_date, month_end)
        p["days"] += (end - start).days + 1
    prev_month = (first - timedelta(days=1)).replace(day=1)
    next_month = month_end + timedelta(days=1)
    return render(request, "leaves/calendar.html", {
        "first": first, "grid": grid, "weekdays": [gettext("Mon"), gettext("Tue"), gettext("Wed"), gettext("Thu"), gettext("Fri"), gettext("Sat"), gettext("Sun")],
        "prev": prev_month.strftime("%Y-%m"), "next": next_month.strftime("%Y-%m"),
        "this_month": today.strftime("%Y-%m"), "is_this_month": first == today.replace(day=1),
        "people": sorted(people.values(), key=lambda p: p["employee"].full_name),
        "away_today": [r for r in leaves if r.start_date <= today <= r.end_date and r.status == Status.APPROVED],
        "busiest": busiest, "full": full, "f": f, "total_days": sum(p["days"] for p in people.values()),
        "departments": Department.objects.order_by("name") if full else None,
        "types": LeaveType.objects.all() if full else None,
        "used_types": sorted({r.leave_type for r in leaves if r.show_type}, key=lambda t: t.order) if full else [],
        "filtered": full and any([f["department"], f["type"], f["q"], f["pending"]]),
    })


# ================================================================ HR: all leaves, balances, certificates
def _filters(request):
    f = {k: request.GET.get(k, "").strip() for k in ("q", "type", "status", "department", "month", "cert")}
    f["year"] = _year(request)
    return f


def _filtered(f):
    qs = LeaveRequest.objects.select_related("employee", "employee__department", "leave_type", "requested_type",
                                             "step").filter(start_date__year=f["year"])
    if f["q"]:
        qs = qs.filter(Q(employee__first_name__icontains=f["q"]) | Q(employee__last_name__icontains=f["q"])
                       | Q(employee__employee_no__icontains=f["q"]) | Q(reason__icontains=f["q"]))
    if f["type"].isdigit():
        qs = qs.filter(leave_type_id=int(f["type"]))
    if f["status"] in Status.values:
        qs = qs.filter(status=f["status"])
    if f["department"].isdigit():
        qs = qs.filter(employee__department_id=int(f["department"]))
    if f["month"].isdigit():
        qs = qs.filter(start_date__month=int(f["month"]))
    if f["cert"] == "missing":
        qs = qs.filter(certificate_status__in=[Cert.AWAITING, Cert.REJECTED])
    elif f["cert"] in Cert.values and f["cert"]:
        qs = qs.filter(certificate_status=f["cert"])
    return qs


@perm_required("leaves.view_all_leaves")
def leave_list(request):
    f = _filters(request)
    qs = _filtered(f)
    if request.GET.get("export") == "xlsx":
        return _export(list(qs), f)
    page = Paginator(qs, PER_PAGE).get_page(request.GET.get("page"))
    today = timezone.localdate()
    away = list(flow.away_on(today))
    soon = list(LeaveRequest.objects.filter(status=Status.APPROVED, start_date__gt=today,
                                            start_date__lte=today + timedelta(days=14))
                .select_related("employee", "leave_type").order_by("start_date")[:12])
    year_qs = LeaveRequest.objects.filter(start_date__year=f["year"])
    stats = [
        {"label": gettext("On leave today"), "value": len(away), "icon": "calendar", "tone": "teal",
         "note": gettext("{0} starting in the next 14 days").format(len(soon))},
        {"label": gettext("Waiting for approval"), "value": year_qs.filter(status=Status.PENDING).count(), "icon": "clock",
         "tone": "amber", "note": gettext("with an approver")},
        {"label": gettext("Days taken in {0}").format(f['year']), "icon": "check", "tone": "green",
         "value": f"{year_qs.filter(status=Status.APPROVED).aggregate(t=Sum('days'))['t'] or 0:g}",
         "note": gettext("{0} approved leaves").format(year_qs.filter(status=Status.APPROVED).count())},
        {"label": gettext("Certificates"), "icon": "file", "tone": "rose",
         "value": flow.certificates_to_check().count(),
         "note": gettext("to verify · {0} not uploaded").format(year_qs.filter(certificate_status__in=[Cert.AWAITING, Cert.REJECTED]).exclude(status__in=[Status.REJECTED, Status.CANCELLED]).count())},
    ]
    return render(request, "leaves/leave_list.html", {
        "page": page, "f": f, "stats": stats, "away": away, "soon": soon, "years": _years(),
        "types": LeaveType.objects.all(), "statuses": Status.choices, "departments": Department.objects.order_by("name"),
        "months": [(i, month_name(i)) for i in range(1, 13)],
        "filtered": any(f[k] for k in ("q", "type", "status", "department", "month", "cert")),
        "can_manage": request.user.has_perm("leaves.manage_leaves"),
    })


def _export(rows, f):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    company = CompanySettings.load()
    wb = Workbook()
    ws = wb.active
    ws.title = gettext("Leaves")
    ws.append([f"{company.name} — Leaves {f['year']}"])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([gettext("Exported {0:%d %b %Y %H:%M}").format(timezone.localtime())])
    ws.append([])
    cols = [(gettext("Number"), 14), ("Employee", 24), (gettext("Employee ID"), 13), (gettext("Department"), 18), (gettext("Leave type"), 18),
            (gettext("Asked as"), 18), (gettext("From"), 12), ("To", 12), (gettext("Days"), 8), (gettext("Status"), 20), (gettext("Certificate"), 20),
            (gettext("Reason"), 40), (gettext("Decided by"), 22)]
    ws.append([c for c, _ in cols])
    for i, (_, w) in enumerate(cols, start=1):
        cell = ws.cell(row=4, column=i)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="4F46E5")
        ws.column_dimensions[get_column_letter(i)].width = w
    for r in rows:
        ws.append([r.number, r.employee.full_name, r.employee.employee_no,
                   r.employee.department.name if r.employee.department else "", r.leave_type.name,
                   r.requested_type.name if r.type_changed else "", r.start_date, r.end_date, float(r.days),
                   r.get_status_display(), r.get_certificate_status_display() if r.certificate_status else "",
                   r.reason, r.decided_by.full_name if r.decided_by else ""])
        for c in (7, 8):
            ws.cell(row=ws.max_row, column=c).number_format = "DD MMM YYYY"
    ws.freeze_panes = "C5"
    ws.auto_filter.ref = f"A4:M{max(ws.max_row, 4)}"
    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(buffer.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="leaves-{f["year"]}.xlsx"'
    return response


@perm_required("leaves.view_all_leaves")
def leave_balances(request):
    year = _year(request)
    q = request.GET.get("q", "").strip()
    dept = request.GET.get("department", "")
    people = Employee.objects.filter(is_active=True).select_related("department").order_by("first_name", "last_name")
    if q:
        people = people.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(employee_no__icontains=q))
    if dept.isdigit():
        people = people.filter(department_id=int(dept))
    types = [t for t in LeaveType.objects.filter(is_active=True) if t.limited]
    if request.GET.get("export") == "xlsx":
        out = []
        for e in people:
            cells = []
            for t in types:
                b = None if t.available_to and t.available_to != e.gender else flow.balance(e, t, year)
                free = b["available"] if b else None
                cells.append("" if free is None else f"{free:g}")
            out.append((e.employee_no, e.full_name, e.department.name if e.department else "", *cells))
        return table_response(CompanySettings.load(), gettext("Leave balances {0}").format(year), [
            (gettext("Employee ID"), 13), (gettext("Employee"), 26), (gettext("Department"), 18)]
            + [(t.name, 14) for t in types], out, f"leave-balances-{year}", gettext("Days available"))
    page = Paginator(people, PER_PAGE).get_page(request.GET.get("page"))
    rows = []
    for e in page.object_list:
        cells = []
        for t in types:
            if t.available_to and t.available_to != e.gender:
                cells.append(None)
            else:
                cells.append(flow.balance(e, t, year))
        rows.append({"employee": e, "cells": cells})
    form = None
    if request.user.has_perm("leaves.manage_leaves"):
        form = AdjustForm(request.POST or None, initial={"year": year})
        if request.method == "POST" and form.is_valid():
            d = form.cleaned_data
            try:
                flow.adjust(d["employee"], d["leave_type"], d["year"], d["days"], d["reason"], request.user)
                messages.success(request, gettext("{0:+g} days of {1} for {2} ({3}).").format(d['days'], d['leave_type'].name.lower(), d['employee'].full_name, d['year']))
                return redirect(f"{reverse('leave_balances')}?year={d['year']}")
            except flow.NotAllowed as error:
                form.add_error(None, str(error))
    return render(request, "leaves/balances.html", {
        "year": year, "years": _years(), "types": types, "rows": rows, "page": page, "q": q, "dept": dept,
        "departments": Department.objects.order_by("name"), "form": form,
        "adjustments": LeaveAdjustment.objects.filter(year=year).select_related("employee", "leave_type",
                                                                                "created_by")[:20],
        "open_adjust": form is not None and form.is_bound,
    })


@perm_required("leaves.manage_leaves")
def leave_certificates(request):
    to_check = list(flow.certificates_to_check().select_related("employee", "employee__department", "leave_type")
                    .order_by("certificate_uploaded_at"))
    missing = list(LeaveRequest.objects.filter(certificate_status__in=[Cert.AWAITING, Cert.REJECTED],
                                               status__in=[Status.PENDING, Status.APPROVED])
                   .select_related("employee", "leave_type").order_by("start_date"))
    checked = (LeaveRequest.objects.filter(certificate_status__in=[Cert.VERIFIED, Cert.REJECTED],
                                           certificate_checked_at__isnull=False)
               .select_related("employee", "leave_type", "certificate_checked_by").order_by("-certificate_checked_at")[:20])
    return render(request, "leaves/certificates.html", {"to_check": to_check, "missing": missing, "checked": checked,
                                                        "check_form": CheckForm()})


# ================================================================ settings
@perm_required("leaves.manage_leave_settings")
def leave_settings(request):
    tab = request.GET.get("tab") if request.GET.get("tab") in ("flow", "holidays") else "types"
    edit = request.GET.get("edit", "")
    form = None
    model, form_class = {"types": (LeaveType, LeaveTypeForm), "flow": (LeaveFlowStep, FlowStepForm),
                         "holidays": (PublicHoliday, HolidayForm)}[tab]
    instance = get_object_or_404(model, pk=edit) if edit.isdigit() else None
    form = form_class(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        if tab == "flow" and instance is None:
            obj.order = (LeaveFlowStep.objects.aggregate(m=Max("order"))["m"] or 0) + 1
        obj.save()
        messages.success(request, gettext("Saved."))
        return redirect(f"{reverse('leave_settings')}?tab={tab}")
    ctx = {"tab": tab, "form": form, "editing": instance, "types": LeaveType.objects.all(),
           "steps": LeaveFlowStep.objects.select_related("rank", "role", "person"),
           "holidays": PublicHoliday.objects.all(), "year": timezone.localdate().year}
    if tab == "holidays":
        ctx["this_year"] = sorted(flow.holidays_between(timezone.localdate().replace(month=1, day=1),
                                                        timezone.localdate().replace(month=12, day=31)).items())
    return render(request, "leaves/settings.html", ctx)


@require_POST
@perm_required("leaves.manage_leave_settings")
def leave_settings_delete(request, kind, pk):
    model = {"types": LeaveType, "flow": LeaveFlowStep, "holidays": PublicHoliday}.get(kind)
    if model is None:
        raise Http404
    obj = get_object_or_404(model, pk=pk)
    if kind == "types" and obj.requests.exists():
        obj.is_active = False
        obj.save(update_fields=["is_active"])
        messages.info(request, gettext("“{0}” has leave requests, so it was switched off instead of deleted.").format(obj.name))
    else:
        obj.delete()
        messages.success(request, gettext("Deleted."))
    return redirect(f"{reverse('leave_settings')}?tab={kind}")


@require_POST
@perm_required("leaves.manage_leave_settings")
def leave_flow_move(request, pk, direction):
    steps = list(LeaveFlowStep.objects.all())
    i = next((n for n, s in enumerate(steps) if s.pk == pk), None)
    if i is None:
        raise Http404
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(steps):
        steps[i], steps[j] = steps[j], steps[i]
        for n, s in enumerate(steps, start=1):
            if s.order != n:
                LeaveFlowStep.objects.filter(pk=s.pk).update(order=n)
    return redirect(f"{reverse('leave_settings')}?tab=flow")
