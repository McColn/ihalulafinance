from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Role
from core.models import CompanySettings
from core.decorators import perm_required

from core.signatures import SignatureForm, serve_png
from . import filters, scope
from .excel import employees_workbook
from accounts.impersonate import can_impersonate
from assets.services import held_by as held_assets

from .forms import DeductionFormSet, DepartmentForm, EmployeeForm, LeadershipRankForm
from .payroll import PAYE_BANDS
from .models import Department, Employee, LeadershipRank
from django.utils.translation import gettext
from core.dates import local_date, month_label

PER_PAGE = 15


def _can_manage(editor, employee):
    """Superuser accounts can only be changed by superusers, and a head of department only
    changes their own people."""
    return (editor.is_superuser or not employee.is_superuser) and scope.can_reach(editor, employee)


def _require_manage(editor, employee):
    if not _can_manage(editor, employee):
        raise PermissionDenied


def _is_fetch(request):
    return request.headers.get("X-Requested-With") == "fetch"


# --------------------------------------------------------------------------
# Employee list, live search and export
# --------------------------------------------------------------------------
@perm_required("employees.view_employee")
def employee_list(request):
    f = filters.read_filters(request.GET)
    user = request.user
    limited = scope.limited_to(user)  # a head of department: their own people only
    queryset = filters.apply_filters(
        scope.visible(user).select_related("department").prefetch_related("groups"), f)
    page = Paginator(queryset, PER_PAGE).get_page(request.GET.get("page"))
    for e in page.object_list:
        e.contract = e.contract_info(f["alert_days"])
    context = {
        "page": page,
        "f": f,
        "contract_states": filters.CONTRACT_STATES.items(),
        "filter_count": filters.active_count(f),
        "chips": filters.chips(f, request.GET),
        "has_query": bool(f["q"]) or filters.active_count(f) > 0,
        "can_add": user.has_perm("employees.add_employee"),
        "can_edit": user.has_perm("employees.change_employee"),
        "can_delete": user.has_perm("employees.delete_employee"),
        # Log in as: needs the permission, and not while already logged in as someone.
        "can_login_as": user.has_perm("employees.impersonate") and not request.session.get("impersonator_id"),
        "can_export": user.has_perm("employees.export_employee"),
    }
    if request.GET.get("partial"):
        return render(request, "employees/_employee_results.html", context)

    today = timezone.localdate()
    soon = today + timedelta(days=f["alert_days"])
    totals = scope.visible(user).aggregate(
        total=Count("pk"),
        active=Count("pk", filter=Q(is_active=True)),
        new=Count("pk", filter=Q(date_joined__gte=today.replace(day=1), date_joined__lte=today)),
        recent=Count("pk", filter=Q(date_joined__gte=today - timedelta(days=90))),
        expiring=Count("pk", filter=Q(is_active=True, contract_end__gte=today, contract_end__lte=soon)),
        expired=Count("pk", filter=Q(is_active=True, contract_end__lt=today)),
    )
    context.update({
        "stats": [
            {"label": gettext("Total employees"), "value": totals["total"], "icon": "users", "tone": "indigo",
             "url": "?", "note": gettext("{0} joined in the last 90 days").format(totals['recent'])},
            {"label": gettext("Active"), "value": totals["active"], "icon": "check", "tone": "green",
             "url": "?status=active", "note": _pct(totals["active"], totals["total"]) + (
                 gettext(" of all employees") if limited is None else gettext(" of your employees"))},
            {"label": gettext("Inactive"), "value": totals["total"] - totals["active"], "icon": "pause", "tone": "slate",
             "url": "?status=inactive", "note": gettext("Cannot sign in")},
            {"label": gettext("Joined this month"), "value": totals["new"], "icon": "user-plus", "tone": "violet",
             "url": f"?joined_from={today.replace(day=1):%Y-%m-%d}", "note": month_label(today)},
            {"label": gettext("Contracts expiring"), "value": totals["expiring"], "icon": "clock", "tone": "amber",
             "url": "?status=active&contract=expiring&sort=contract", "note": gettext("Within {0} days").format(f['alert_days']),
             "alert": totals["expiring"] > 0},
            {"label": gettext("Contracts expired"), "value": totals["expired"], "icon": "alert", "tone": "rose",
             "url": "?status=active&contract=expired&sort=contract", "note": gettext("Active employees, past due date"),
             "alert": totals["expired"] > 0},
        ],
        "departments": Department.objects.all() if limited is None else limited,
        "limited": limited,
        "roles": Role.objects.all(),
        "ranks": LeadershipRank.objects.order_by("level"),
        "types": Employee.EmploymentType.choices,
        "genders": Employee.Gender.choices,
        "sorts": [(key, label) for key, (label, _order) in filters.SORTS.items()],
    })
    return render(request, "employees/employee_list.html", context)


def _pct(part, whole):
    return f"{round(100 * part / whole)}%" if whole else "0%"


@perm_required("employees.export_employee")
def employee_export(request):
    f = filters.read_filters(request.GET)
    include_salary = request.user.has_perm("employees.view_salary")
    queryset = filters.apply_filters(
        scope.visible(request.user).select_related("department", "manager").prefetch_related("groups", "other_deductions"), f)
    return employees_workbook(queryset, filters.describe(f), f["alert_days"], include_salary=include_salary)


@require_POST
@perm_required("employees.change_employee")
def employee_bulk_status(request):
    activate = request.POST.get("action") == "activate"
    ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
    queryset = scope.visible(request.user).filter(pk__in=ids).exclude(pk=request.user.pk)
    if not request.user.is_superuser:
        queryset = queryset.exclude(is_superuser=True)
    count = queryset.exclude(is_active=activate).update(is_active=activate, updated_at=timezone.now())
    skipped = len(ids) - queryset.count()
    word = "activated" if activate else "deactivated"
    messages.success(request, gettext("{0} employee{1} {2}.").format(count, 's' if count != 1 else '', word))
    if skipped:
        messages.warning(request, gettext("{0} selected account{1} skipped (your own account and accounts you may not change).").format(skipped, 's were' if skipped != 1 else ' was'))
    return redirect(request.POST.get("next") or "employee_list")


# --------------------------------------------------------------------------
# One employee
# --------------------------------------------------------------------------
def _leave_summary(request, employee, is_self):
    """The profile's leave card: balances (consumption) per type and the year's requests."""
    user = request.user
    if not (is_self or user.has_perm("leaves.view_all_leaves") or user.has_perm("leaves.manage_leaves")
            or employee.manager_id == user.pk):
        return None
    from leaves import services as leave_flow
    from leaves.models import LeaveRequest
    today = timezone.localdate()
    y = request.GET.get("leave_year", "")
    year = int(y) if y.isdigit() and 2000 <= int(y) <= 2100 else today.year
    mine = LeaveRequest.objects.filter(employee=employee)
    years = sorted({d.year for d in mine.dates("start_date", "year")} | {today.year}, reverse=True)
    from leaves.views import year_requests
    requests = list(year_requests(mine, year).select_related("leave_type", "requested_type", "step"))
    balances = leave_flow.balances(employee, year)
    return {"year": year, "years": years, "balances": balances, "requests": requests,
            "taken": sum(b["taken"] for b in balances), "pending": sum(b["pending"] for b in balances),
            "away": next((r for r in requests if r.is_current), None),
            "missing": sum(1 for r in requests if r.certificate_missing)}


@login_required
def employee_detail(request, pk, password_form=None):
    employee = get_object_or_404(
        Employee.objects.select_related("department", "manager").prefetch_related("groups", "other_deductions"), pk=pk)
    user = request.user
    is_self = employee.pk == user.pk
    if not scope.can_open(user, employee):
        raise PermissionDenied
    manageable = _can_manage(user, employee)
    can_manage_access = manageable and user.has_perm("employees.manage_access") and not is_self
    tenure = _tenure(employee.date_joined)
    company = CompanySettings.load()
    show_salary = is_self or user.has_perm("employees.view_salary") or user.has_perm("employees.change_salary")
    from payroll.views import payslips_for
    payslips = payslips_for(employee, user)
    return render(request, "employees/employee_detail.html", {
        "employee": employee,
        "signature_form": SignatureForm() if is_self else None,
        "can_see_signature": is_self or (manageable and user.has_perm("employees.change_employee")),
        "contract": employee.contract_info(company.contract_alert_days),
        "show_salary": show_salary,
        "salary": employee.salary_breakdown(company) if show_salary else None,
        "can_edit_salary": manageable and user.has_perm("employees.change_employee") and user.has_perm("employees.change_salary"),
        "is_self": is_self,
        "payslips": payslips[:6] if payslips is not None else None,
        "payslip_count": payslips.count() if payslips is not None else 0,
        "tenure": tenure,
        "assets_held": (list(held_assets(employee)) if is_self or user.has_perm("assets.view_asset") else None),
        "leaves": _leave_summary(request, employee, is_self),
        "reports": employee.reports.filter(is_active=True).select_related("department")[:8],
        "reports_count": employee.reports.filter(is_active=True).count(),
        "can_edit": manageable and user.has_perm("employees.change_employee"),
        "can_delete": manageable and user.has_perm("employees.delete_employee") and not is_self,
        "can_toggle": manageable and user.has_perm("employees.change_employee") and not is_self,
        "can_manage_access": can_manage_access,
        "can_login_as": can_impersonate(user, employee, request),
        "password_form": password_form or (SetPasswordForm(employee) if can_manage_access else None),
        "open_password": password_form is not None,
    })


def _tenure(joined):
    if not joined:
        return ""
    days = (timezone.localdate() - joined).days
    if days < 0:
        return gettext("Starts ") + format(local_date(joined), "%d %b %Y")
    years, rest = divmod(days, 365)
    months = rest // 30
    if years:
        return f"{years} yr{'s' if years > 1 else ''}" + (f" {months} mo" if months else "")
    if months:
        return gettext("{0} month{1}").format(months, 's' if months > 1 else '')
    return f"{days} day{'s' if days != 1 else ''}"


def _employee_form(request, employee=None):
    form = EmployeeForm(request.POST or None, request.FILES or None, instance=employee, editor=request.user)
    formset = None
    if form.manages_salary:
        formset = DeductionFormSet(request.POST or None, instance=employee or Employee(), prefix="deductions")
    if request.method == "POST" and form.is_valid() and (formset is None or formset.is_valid()):
        if employee and request.POST.get("remove_photo") and not request.FILES.get("photo"):
            form.instance.photo.delete(save=False)
            form.instance.photo = ""
        with transaction.atomic():
            saved = form.save()
            if formset is not None:
                formset.instance = saved
                formset.save()
        messages.success(request, gettext("{0} has been {1}.").format(saved.full_name, 'updated' if employee else 'added'))
        return redirect("employee_detail", pk=saved.pk)
    company = CompanySettings.load()
    return render(request, "employees/employee_form.html", {
        "form": form, "employee": employee, "formset": formset,
        "payroll_rates": {
            "nssf": float(company.nssf_rate), "nhif": float(company.nhif_rate), "heslb": float(company.heslb_rate),
            "bands": [[float(upper) if upper is not None else None, float(rate)] for upper, rate in PAYE_BANDS],
        },
    })


@perm_required("employees.add_employee")
def employee_add(request):
    return _employee_form(request)


@perm_required("employees.change_employee")
def employee_edit(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    _require_manage(request.user, employee)
    return _employee_form(request, employee)


@require_POST
@perm_required("employees.delete_employee")
def employee_delete(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    _require_manage(request.user, employee)
    if employee.pk == request.user.pk:
        messages.error(request, gettext("You cannot delete your own account."))
        return redirect("employee_detail", pk=pk)
    name = employee.full_name
    if employee.photo:
        employee.photo.delete(save=False)
    if employee.signature:
        employee.signature.delete(save=False)
    employee.delete()
    messages.success(request, gettext("{0} has been deleted.").format(name))
    return redirect("employee_list")


@require_POST
@perm_required("employees.change_employee")
def employee_toggle_status(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    _require_manage(request.user, employee)
    if employee.pk == request.user.pk:
        messages.error(request, gettext("You cannot deactivate your own account."))
    else:
        employee.is_active = not employee.is_active
        employee.save(update_fields=["is_active", "updated_at"])
        state = "activated" if employee.is_active else "deactivated"
        messages.success(request, gettext("{0} has been {1}.").format(employee.full_name, state))
    return redirect(request.POST.get("next") or employee.get_absolute_url())


@require_POST
@perm_required("employees.manage_access")
def employee_set_password(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    _require_manage(request.user, employee)
    if employee.pk == request.user.pk:
        return redirect("password_change")
    form = SetPasswordForm(employee, request.POST)
    if form.is_valid():
        form.save()
        messages.success(request, gettext("A new password has been set for {0}.").format(employee.full_name))
        return redirect(employee.get_absolute_url())
    return employee_detail(request, pk, password_form=form)


# --------------------------------------------------------------------------
# Departments (add / edit in a popup on the list page)
# --------------------------------------------------------------------------
@perm_required("employees.view_department")
def department_list(request, form=None, editing=None):
    q = request.GET.get("q", "").strip()
    departments = Department.objects.select_related("head").annotate(
        total=Count("employees", distinct=True),
        active=Count("employees", filter=Q(employees__is_active=True), distinct=True),
    )
    if q:
        departments = departments.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(description__icontains=q))
    unassigned = Employee.objects.filter(department__isnull=True).count()
    return render(request, "employees/department_list.html", {
        "departments": departments,
        "q": q,
        "unassigned": unassigned,
        "form": form,
        "editing": editing,
        "can_add": request.user.has_perm("employees.add_department"),
        "can_edit": request.user.has_perm("employees.change_department"),
        "can_delete": request.user.has_perm("employees.delete_department"),
        "can_view_employees": request.user.has_perm("employees.view_employee"),
        "limited": scope.limited_to(request.user),
    })


def _department_form(request, department=None):
    form = DepartmentForm(request.POST or None, instance=department)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, gettext("Department “{0}” has been saved.").format(saved.name))
        return redirect("department_list")
    if _is_fetch(request):
        return render(request, "employees/_department_form.html", {"form": form, "editing": department})
    return department_list(request, form=form, editing=department or Department())


@perm_required("employees.add_department")
def department_add(request):
    return _department_form(request)


@perm_required("employees.change_department")
def department_edit(request, pk):
    return _department_form(request, get_object_or_404(Department, pk=pk))


@require_POST
@perm_required("employees.delete_department")
def department_delete(request, pk):
    department = get_object_or_404(Department, pk=pk)
    name = department.name
    department.delete()
    messages.success(request, gettext("Department “{0}” has been deleted. Its employees now have no department.").format(name))
    return redirect("department_list")


# --------------------------------------------------------------------------
# Acting leaders (Ag. / Kaimu)
# --------------------------------------------------------------------------
def can_manage_acting(user):
    """Leaders appoint their own stand-in; "manage acting" may appoint for anyone."""
    from .ranks import is_leader
    return user.has_perm("employees.manage_acting") or is_leader(user)


def _acting_page(request, form=None):
    from payments.models import PaymentRequest

    from .models import ActingAssignment
    from .forms import ActingForm
    user = request.user
    if not (can_manage_acting(user) or ActingAssignment.objects.filter(acting=user).exists()):
        raise PermissionDenied
    qs = ActingAssignment.objects.select_related("leader", "leader__department", "acting", "acting__department",
                                                 "created_by")
    if not user.has_perm("employees.manage_acting"):
        qs = qs.filter(Q(leader=user) | Q(acting=user) | Q(created_by=user))
    today = timezone.localdate()
    current, upcoming, past = [], [], []
    for a in qs:
        a.days_left = (a.end_date - today).days + 1
        a.can_end = user.has_perm("employees.manage_acting") or a.leader_id == user.pk or a.created_by_id == user.pk
        {"current": current, "upcoming": upcoming, "past": past}[a.state(today)].append(a)
    waiting = dict(PaymentRequest.objects.filter(status=PaymentRequest.Status.IN_REVIEW,
                                                 holder_id__in=[a.leader_id for a in current])
                   .values_list("holder_id").annotate(n=Count("pk")))
    for a in current:
        a.waiting = waiting.get(a.leader_id, 0)
    can_appoint = can_manage_acting(user)
    return render(request, "employees/acting_list.html", {
        "current": current, "upcoming": upcoming, "past": past[:30], "today": today,
        "can_appoint": can_appoint, "manages_all": user.has_perm("employees.manage_acting"),
        "form": form or (ActingForm(user=user) if can_appoint else None), "open_form": form is not None,
    })


@login_required
def acting_list(request):
    return _acting_page(request)


@login_required
@require_POST
def acting_add(request):
    from core.notify import notify

    from .forms import ActingForm
    if not can_manage_acting(request.user):
        raise PermissionDenied
    form = ActingForm(request.POST, user=request.user)
    if not form.is_valid():
        return _acting_page(request, form)
    a = form.save(commit=False)
    a.created_by = request.user
    a.save()
    role = a.leader.job_title or a.leader.rank_name
    period = f"{a.start_date:%d %b} to {a.end_date:%d %b %Y}"
    notify([a.acting], f"{request.user.full_name} appointed you Ag. {role} for {a.leader.full_name}, {period}."
                       " Requests sent to them come to you.", _acting_url(), request.user,
           icon="users", tone="amber")
    notify([a.leader], f"{a.acting.full_name} will act for you (Ag.) from {period}.", _acting_url(),
           request.user, icon="users", tone="blue")
    messages.success(request, gettext("{0} will act for {1} from {2}.").format(a.acting.full_name, a.leader.full_name, period))
    return redirect("acting_list")


@login_required
@require_POST
def acting_end(request, pk):
    from core.notify import notify

    from .models import ActingAssignment
    a = get_object_or_404(ActingAssignment.objects.select_related("leader", "acting"), pk=pk)
    user = request.user
    if not (user.has_perm("employees.manage_acting") or a.leader_id == user.pk or a.created_by_id == user.pk):
        raise PermissionDenied
    today = timezone.localdate()
    if a.start_date >= today:
        a.delete()  # never started (or starts today): nothing to keep
    elif a.end_date >= today:
        a.end_date = today - timedelta(days=1)
        a.save(update_fields=["end_date"])
    notify([a.acting], f"Your acting role for {a.leader.full_name} has ended.", _acting_url(), user,
           icon="users", tone="slate")
    messages.success(request, gettext("{0} is back: {1} no longer acts for them.").format(a.leader.full_name, a.acting.full_name))
    return redirect("acting_list")


def _acting_url():
    from django.urls import reverse
    return reverse("acting_list")


# --------------------------------------------------------------------------
# Leadership ranks (Settings; add / edit in a popup on the list page)
# --------------------------------------------------------------------------
@perm_required("employees.view_leadershiprank")
def rank_list(request, form=None, editing=None):
    from .ranks import head_rank
    ranks = list(LeadershipRank.objects.annotate(total=Count("employees", filter=Q(employees__is_active=True))))
    lowest = ranks[0] if ranks else None
    if lowest:  # people without a rank hold the lowest one
        lowest.total += Employee.objects.filter(rank__isnull=True, is_active=True).count()
    head = head_rank(ranks)
    # Department heads who hold the head rank only through heading a department (not counted above).
    heads = (Employee.objects.filter(departments_led__isnull=False, is_active=True)
             .exclude(rank=head).distinct().count()) if head else 0
    return render(request, "employees/rank_list.html", {
        "ranks": ranks,
        "ladder": list(reversed(ranks)),  # shown top (most senior) to bottom
        "lowest": lowest,
        "head": head,
        "heads": heads,
        "approvers": [r for r in ranks if r.can_approve],
        "form": form,
        "editing": editing,
        "can_add": request.user.has_perm("employees.add_leadershiprank"),
        "can_edit": request.user.has_perm("employees.change_leadershiprank"),
        "can_delete": request.user.has_perm("employees.delete_leadershiprank"),
        # The counts are of the whole company; a head's list is not.
        "can_view_employees": request.user.has_perm("employees.view_employee") and scope.limited_to(request.user) is None,
    })


def _rank_form(request, rank=None):
    form = LeadershipRankForm(request.POST or None, instance=rank)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, gettext("Rank “{0}” has been saved.").format(saved.name))
        return redirect("rank_list")
    if _is_fetch(request):
        return render(request, "employees/_rank_form.html", {"form": form, "editing": rank})
    return rank_list(request, form=form, editing=rank or LeadershipRank())


@perm_required("employees.add_leadershiprank")
def rank_add(request):
    return _rank_form(request)


@perm_required("employees.change_leadershiprank")
def rank_edit(request, pk):
    return _rank_form(request, get_object_or_404(LeadershipRank, pk=pk))


@require_POST
@perm_required("employees.delete_leadershiprank")
def rank_delete(request, pk):
    rank = get_object_or_404(LeadershipRank, pk=pk)
    if rank.can_approve and not LeadershipRank.objects.filter(can_approve=True).exclude(pk=pk).exists():
        messages.error(request, gettext("“{0}” is the only rank that gives the final approval. Give another rank that power first.").format(rank.name))
        return redirect("rank_list")
    if LeadershipRank.objects.count() == 1:
        messages.error(request, gettext("Keep at least one rank."))
        return redirect("rank_list")
    name, moved = rank.name, rank.employees.count()
    rank.delete()  # its holders fall back to the lowest rank
    lowest = LeadershipRank.objects.order_by("level").first()
    note = gettext(" Its {0} employee{1} now hold{2} the lowest rank ({3}).").format(moved, 's' if moved != 1 else '', 's' if moved == 1 else '', lowest.name) if moved else ""
    messages.success(request, gettext("Rank “{0}” has been deleted.{1}").format(name, note))
    return redirect("rank_list")


@require_POST
@perm_required("employees.add_leadershiprank")
def rank_seed(request):
    from .rank_defaults import seed
    added = seed(LeadershipRank)
    if added:
        messages.success(request, gettext("Added {0} standard rank{1}.").format(added, 's' if added != 1 else ''))
    else:
        messages.info(request, gettext("All the standard ranks are already there."))
    return redirect("rank_list")


@login_required
def signature_image(request, pk):
    """A signature is shown only to its owner and to those who may edit that account."""
    employee = get_object_or_404(Employee, pk=pk)
    user = request.user
    if employee.pk != user.pk and not (user.has_perm("employees.change_employee") and _can_manage(user, employee)):
        raise PermissionDenied
    return serve_png(employee.signature)


@require_POST
@login_required
def my_signature(request):
    """Everyone sets their own signature, from My profile."""
    form = SignatureForm(request.POST, request.FILES)
    if form.is_valid():
        form.apply_signature(request.user)
        messages.success(request, gettext("Your signature has been saved."))
    else:
        messages.error(request, " ".join(e for errors in form.errors.values() for e in errors))
    return redirect("employee_detail", pk=request.user.pk)
