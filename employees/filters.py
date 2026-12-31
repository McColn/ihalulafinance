"""
Search, filters and sorting of the employee list. The same rules drive the
page, the live search and the Excel export, so they always agree.
"""
from datetime import date, timedelta

from django.db.models import F, Q
from django.utils import timezone

from accounts.models import Role
from core.models import CompanySettings

from .models import Department, Employee, LeadershipRank
from .phone import looks_like_phone, normalize_phone
from django.utils.translation import gettext, gettext_lazy
from core.dates import local_date

SORTS = {
    "name": (gettext_lazy("Name A–Z"), ["first_name", "last_name"]),
    "-name": (gettext_lazy("Name Z–A"), ["-first_name", "-last_name"]),
    "-joined": (gettext_lazy("Newest joined"), ["-date_joined", "-pk"]),
    "joined": (gettext_lazy("Oldest joined"), ["date_joined", "pk"]),
    "department": (gettext_lazy("Department"), ["department__name", "first_name"]),
    "contract": (gettext_lazy("Contract due soonest"), [F("contract_end").asc(nulls_last=True), "first_name"]),
    "id": (gettext_lazy("Employee ID"), ["employee_no"]),
}
DEFAULT_SORT = "name"


def _date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _int(value):
    return int(value) if value and str(value).isdigit() else None


CONTRACT_STATES = {
    "expiring": gettext_lazy("Contract expiring soon"),
    "expired": gettext_lazy("Contract expired"),
    "active": gettext_lazy("Contract running"),
    "none": gettext_lazy("No contract due date"),
}


def read_filters(params, alert_days=None):
    """Clean filter values from a GET QueryDict."""
    return {
        "alert_days": alert_days if alert_days is not None else CompanySettings.load().contract_alert_days,
        "contract": params.get("contract") if params.get("contract") in CONTRACT_STATES else "",
        "q": params.get("q", "").strip(),
        "status": params.get("status") if params.get("status") in ("active", "inactive") else "",
        "department": params.get("department") if params.get("department") == "none" else _int(params.get("department")),
        "type": params.get("type") if params.get("type") in Employee.EmploymentType.values else "",
        "gender": params.get("gender") if params.get("gender") in Employee.Gender.values else "",
        "role": _int(params.get("role")),
        "rank": _int(params.get("rank")),
        "joined_from": _date(params.get("joined_from")),
        "joined_to": _date(params.get("joined_to")),
        "sort": params.get("sort") if params.get("sort") in SORTS else DEFAULT_SORT,
    }


def apply_filters(queryset, f):
    if f["q"]:
        q = f["q"]
        match = (Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(email__icontains=q)
                 | Q(employee_no__icontains=q) | Q(job_title__icontains=q) | Q(department__name__icontains=q))
        parts = q.split()
        if len(parts) >= 2:
            match |= Q(first_name__icontains=parts[0], last_name__icontains=parts[-1])
        if looks_like_phone(q):
            phone = normalize_phone(q)
            digits = "".join(ch for ch in q if ch.isdigit()).lstrip("0")
            match |= Q(phone=phone) if phone else Q()
            match |= Q(phone__contains=digits) if digits else Q()
        queryset = queryset.filter(match)
    if f["status"]:
        queryset = queryset.filter(is_active=f["status"] == "active")
    if f["department"] == "none":
        queryset = queryset.filter(department__isnull=True)
    elif f["department"]:
        queryset = queryset.filter(department_id=f["department"])
    if f["type"]:
        queryset = queryset.filter(employment_type=f["type"])
    if f["gender"]:
        queryset = queryset.filter(gender=f["gender"])
    if f["role"]:
        queryset = queryset.filter(groups__pk=f["role"])
    if f["rank"]:
        lowest = LeadershipRank.objects.order_by("level").values_list("pk", flat=True).first()
        rank_q = Q(rank_id=f["rank"])
        if f["rank"] == lowest:
            rank_q |= Q(rank__isnull=True)  # no rank set = the lowest rank
        queryset = queryset.filter(rank_q)
    if f["contract"]:
        today = timezone.localdate()
        soon = today + timedelta(days=f["alert_days"])
        queryset = queryset.filter(**{
            "expiring": {"contract_end__gte": today, "contract_end__lte": soon},
            "expired": {"contract_end__lt": today},
            "active": {"contract_end__gt": soon},
            "none": {"contract_end__isnull": True},
        }[f["contract"]])
    if f["joined_from"]:
        queryset = queryset.filter(date_joined__gte=f["joined_from"])
    if f["joined_to"]:
        queryset = queryset.filter(date_joined__lte=f["joined_to"])
    return queryset.order_by(*SORTS[f["sort"]][1]).distinct()


def active_count(f):
    """How many filters (not search or sort) are set, for the filter badge."""
    keys = ("status", "contract", "department", "type", "gender", "role", "rank", "joined_from", "joined_to")
    return sum(1 for k in keys if f[k])


def describe(f):
    """Human-readable list of the filters in use (for the Excel header)."""
    parts = []
    if f["q"]:
        parts.append(f"Search: {f['q']}")
    if f["status"]:
        parts.append(f"Status: {f['status'].title()}")
    if f["contract"]:
        parts.append(CONTRACT_STATES[f["contract"]])
    if f["department"] == "none":
        parts.append("Department: none")
    elif f["department"]:
        dept = Department.objects.filter(pk=f["department"]).first()
        parts.append(f"Department: {dept or '—'}")
    if f["type"]:
        parts.append(f"Type: {Employee.EmploymentType(f['type']).label}")
    if f["gender"]:
        parts.append(f"Gender: {Employee.Gender(f['gender']).label}")
    if f["role"]:
        parts.append(f"Role: {Role.objects.filter(pk=f['role']).first() or '—'}")
    if f["rank"]:
        parts.append(f"Rank: {LeadershipRank.objects.filter(pk=f['rank']).first() or '—'}")
    if f["joined_from"]:
        parts.append(gettext("Joined from {0:%d %b %Y}").format(local_date(f['joined_from'])))
    if f["joined_to"]:
        parts.append(gettext("Joined to {0:%d %b %Y}").format(local_date(f['joined_to'])))
    return parts


def chips(f, params):
    """Removable chips for the filters in use: [{"label", "url"}]."""
    def without(*keys):
        rest = params.copy()
        for key in keys + ("page", "partial"):
            rest.pop(key, None)
        encoded = rest.urlencode()
        return f"?{encoded}" if encoded else "?"

    result = []
    if f["status"]:
        result.append({"label": f["status"].title(), "url": without("status")})
    if f["contract"]:
        result.append({"label": CONTRACT_STATES[f["contract"]], "url": without("contract")})
    if f["department"] == "none":
        result.append({"label": gettext("No department"), "url": without("department")})
    elif f["department"]:
        name = Department.objects.filter(pk=f["department"]).values_list("name", flat=True).first()
        result.append({"label": name or gettext("Department"), "url": without("department")})
    if f["type"]:
        result.append({"label": Employee.EmploymentType(f["type"]).label, "url": without("type")})
    if f["gender"]:
        result.append({"label": Employee.Gender(f["gender"]).label, "url": without("gender")})
    if f["role"]:
        name = Role.objects.filter(pk=f["role"]).values_list("name", flat=True).first()
        result.append({"label": f"Role: {name or '—'}", "url": without("role")})
    if f["rank"]:
        name = LeadershipRank.objects.filter(pk=f["rank"]).values_list("name", flat=True).first()
        result.append({"label": f"Rank: {name or '—'}", "url": without("rank")})
    if f["joined_from"] or f["joined_to"]:
        start = f"{local_date(f['joined_from']):%d %b %Y}" if f["joined_from"] else "…"
        end = f"{local_date(f['joined_to']):%d %b %Y}" if f["joined_to"] else gettext("today")
        result.append({"label": gettext("Joined {0} – {1}").format(start, end), "url": without("joined_from", "joined_to")})
    return result
