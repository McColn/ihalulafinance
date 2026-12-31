"""
Numbers and chart geometry for the dashboard. Every chart is drawn by the
template from what is built here (HTML bars, an SVG donut), so the page needs
no chart library. Each section is built only for people allowed to see it.

Colours: one categorical palette, validated for colour-blind separation in
light and dark mode (dataviz validate_palette.js). Hues are given out in this
fixed order and follow the department, never its rank; more than eight
departments fold into a grey "Other".
"""
import math
from datetime import date, timedelta

from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from core.dates import month_label

PALETTE = ["#3d4fd6", "#c8902a", "#1f9d74", "#e0702e", "#2b9bd8", "#c2569e", "#8f9a1f", "#7b5ae0"]
OTHER = "#8b93a7"
MAX_SLICES = 8

# Who sees which dashboard (see build; directors and heads: employees/scope.py).
FINANCE = ("payments.process_payment", "payroll.view_payroll", "finance.view_income", "finance.view_expense")


def pct(part, whole):
    return round(part * 100 / whole, 1) if whole else 0


def pct_label(part, whole):
    value = pct(part, whole)
    return f"{value:g}%"


def nice_max(value, count=4, whole=True):
    """The axis maximum: a round gridline step times count, just above value.
    whole=True (counts of people) keeps every gridline on a whole number."""
    if value <= 0:
        return count
    raw = value / count
    exp = 10 ** math.floor(math.log10(raw))
    for m in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 7.5, 8, 10):
        step = m * exp
        if whole and step != int(step):
            continue
        if raw <= step:
            break
    step = max(step, 1)
    top = step * count
    return int(top) if top == int(top) else top


def compact(value):
    """12_400_000 -> "12.4M" for axis ticks and bar labels."""
    value = float(value or 0)
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= size:
            return f"{value / size:.1f}".rstrip("0").rstrip(".") + unit
    return f"{value:,.0f}"


def ticks(top, count=4):
    """Gridline values from 0 to top, as (value, percent from the bottom)."""
    return [{"value": top * i / count, "label": compact(top * i / count), "at": 100 * i / count}
            for i in range(count + 1)]


# ---------------------------------------------------------------------------
# Donut geometry
# ---------------------------------------------------------------------------
def _point(cx, cy, r, angle):
    return cx + r * math.sin(angle), cy - r * math.cos(angle)


def _arc(cx, cy, r_out, r_in, start, end):
    large = 1 if end - start > math.pi else 0
    x1, y1 = _point(cx, cy, r_out, start)
    x2, y2 = _point(cx, cy, r_out, end)
    x3, y3 = _point(cx, cy, r_in, end)
    x4, y4 = _point(cx, cy, r_in, start)
    return (f"M{x1:.2f},{y1:.2f} A{r_out},{r_out} 0 {large} 1 {x2:.2f},{y2:.2f} "
            f"L{x3:.2f},{y3:.2f} A{r_in},{r_in} 0 {large} 0 {x4:.2f},{y4:.2f} Z")


def donut(slices, cx=100, cy=100, r_out=92, r_in=64):
    """Add an SVG path to each slice (dicts with "value"). A slice that is the whole
    circle is drawn as two halves, since one arc cannot close on itself."""
    total = sum(s["value"] for s in slices)
    angle = 0.0
    for s in slices:
        if not total or not s["value"]:
            s["paths"] = []
            continue
        sweep = 2 * math.pi * s["value"] / total
        if sweep >= 2 * math.pi - 1e-6:
            s["paths"] = [_arc(cx, cy, r_out, r_in, 0, math.pi), _arc(cx, cy, r_out, r_in, math.pi, 2 * math.pi)]
        else:
            s["paths"] = [_arc(cx, cy, r_out, r_in, angle, angle + sweep)]
        angle += sweep
    return slices


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------
def people_section(today):
    from employees.models import Department, Employee, LeadershipRank

    staff = Employee.objects.all()
    totals = staff.aggregate(
        total=Count("pk"),
        active=Count("pk", filter=Q(is_active=True)),
        year=Count("pk", filter=Q(date_joined__year=today.year)),
    )
    total, active = totals["total"], totals["active"]
    inactive = total - active
    list_url = reverse("employee_list")
    stats = [
        {"label": gettext("Total employees"), "value": total, "icon": "users", "tone": "indigo", "url": list_url,
         "note": gettext("{0} joined in {1}").format(totals['year'], today.year)},
        {"label": gettext("Active employees"), "value": active, "icon": "check", "tone": "green",
         "url": list_url + "?status=active", "note": pct_label(active, total) + gettext(" of all employees")},
        {"label": gettext("Inactive employees"), "value": inactive, "icon": "pause", "tone": "rose",
         "url": list_url + "?status=inactive", "note": pct_label(inactive, total) + gettext(" of all employees")},
    ]

    # Employees per department. Hues follow the department (alphabetical order),
    # so the cards and the donut agree; past eight, the smallest fold into Other.
    departments = list(Department.objects.annotate(
        n=Count("employees"), n_active=Count("employees", filter=Q(employees__is_active=True)),
    ).order_by("name"))
    unassigned = staff.filter(department__isnull=True).count()
    named = len(departments) + (1 if unassigned else 0)
    if named > MAX_SLICES:
        keep = {d.pk for d in sorted(departments, key=lambda d: (-d.n, d.name))[:MAX_SLICES - 1]}
    else:
        keep = {d.pk for d in departments}
    hue = 0
    cards, slices, other = [], [], 0
    for d in departments:
        color = None
        if d.pk in keep:
            color = PALETTE[hue]
            hue += 1
            slices.append({"label": d.name, "value": d.n, "color": color})
        else:
            other += d.n
        cards.append({"name": d.name, "code": d.code, "count": d.n, "active": d.n_active,
                      "share": pct(d.n, total), "share_label": pct_label(d.n, total),
                      "color": color or OTHER, "url": f"{list_url}?department={d.pk}"})
    if unassigned:
        cards.append({"name": gettext("No department"), "code": "", "count": unassigned, "active": None,
                      "share": pct(unassigned, total), "share_label": pct_label(unassigned, total),
                      "color": OTHER, "url": f"{list_url}?department=none", "muted": True})
        other += unassigned
    if other:
        label = gettext("Other & unassigned") if unassigned and named > MAX_SLICES else (
            gettext("No department") if unassigned else gettext("Other"))
        slices.append({"label": label, "value": other, "color": OTHER})
    for s in slices:
        s["share_label"] = pct_label(s["value"], total)
    cards.sort(key=lambda c: (c.get("muted", False), -c["count"], c["name"]))
    biggest = max((c["count"] for c in cards), default=0)
    for c in cards:
        c["bar"] = pct(c["count"], biggest)

    # Joined per month, the last twelve months including this one.
    months = []
    y, m = today.year, today.month
    for _ in range(12):
        months.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    months.reverse()
    first = date(*months[0], 1)
    joined = {(row["date_joined__year"], row["date_joined__month"]): row["n"] for row in
              staff.filter(date_joined__gte=first, date_joined__lte=today)
              .values("date_joined__year", "date_joined__month").annotate(n=Count("pk"))}
    series = [joined.get(k, 0) for k in months]
    top = nice_max(max(series, default=0))
    joined_bars = [{"label": month_label(date(yy, mm, 1), "%b"), "full": month_label(date(yy, mm, 1)),
                    "value": v, "height": pct(v, top), "current": (yy, mm) == (today.year, today.month),
                    "url": f"{list_url}?joined_from={date(yy, mm, 1):%Y-%m-%d}"}
                   for (yy, mm), v in zip(months, series)]

    # Leadership ranks: active people per rank, most senior first.
    ranks = list(LeadershipRank.objects.annotate(
        n=Count("employees", filter=Q(employees__is_active=True))).order_by("-level", "name"))
    no_rank = staff.filter(is_active=True, rank__isnull=True).count()
    rank_rows = [{"label": r.name, "value": r.n} for r in ranks]
    if no_rank:
        rank_rows.append({"label": gettext("No rank"), "value": no_rank, "muted": True})
    rank_top = max((r["value"] for r in rank_rows), default=0)
    for r in rank_rows:
        r["width"] = pct(r["value"], rank_top)
        r["share_label"] = pct_label(r["value"], active)

    return {
        "stats": stats, "total": total, "active": active,
        "departments": cards, "department_count": len(departments),
        "donut": donut(slices), "slices": slices,
        "joined": joined_bars, "joined_total": sum(series), "joined_ticks": ticks(top),
        "ranks": rank_rows, "active_label": f"{active:,}",
    }


def cash_section(user, today):
    """Money in and out this month and this year, from the same records as the cash flow page.
    Each side needs its own permission; the net needs both. None for people who see neither."""
    from finance.models import Expense, Income

    if today.month > 1:
        last = (today.year, today.month - 1)
    else:
        last = (today.year - 1, 12)

    def totals(model):
        month, year = Q(date__year=today.year, date__month=today.month), Q(date__year=today.year)
        row = model.objects.aggregate(
            month=Sum("amount", filter=month), year=Sum("amount", filter=year),
            last=Sum("amount", filter=Q(date__year=last[0], date__month=last[1])))
        return {k: v or 0 for k, v in row.items()}

    money_in = totals(Income) if user.has_perm("finance.view_income") else None
    money_out = totals(Expense) if user.has_perm("finance.view_expense") else None
    this_year = f"?year={today.year}"
    this_month = f"{this_year}&month={today.month}"
    before = gettext("Last month: {0}")
    cards = []
    if money_in:
        cards.append({"label": gettext("Money in this month"), "value": money_in["month"], "icon": "download",
                      "tone": "green", "url": reverse("income_list") + this_month,
                      "note": before.format(compact(money_in["last"]))})
    if money_out:
        cards.append({"label": gettext("Money out this month"), "value": money_out["month"], "icon": "upload",
                      "tone": "rose", "url": reverse("expense_list") + this_month,
                      "note": before.format(compact(money_out["last"]))})
    if money_in and money_out:
        net, year_net = money_in["month"] - money_out["month"], money_in["year"] - money_out["year"]
        if net > 0:
            note = gettext("more came in than went out")
        elif net < 0:
            note = gettext("more went out than came in")
        else:
            note = gettext("money in and out are equal")
        cards.append({"label": gettext("Net cash flow this month"), "value": net, "icon": "trend",
                      "tone": "blue" if net >= 0 else "orange", "url": reverse("cash_flow") + this_month, "note": note})
        cards.append({"label": gettext("Net cash flow this year"), "value": year_net, "icon": "chart",
                      "tone": "indigo" if year_net >= 0 else "orange", "url": reverse("cash_flow") + this_year,
                      "note": gettext("In {0} · Out {1}").format(compact(money_in["year"]), compact(money_out["year"]))})
    return cards or None


def payroll_section():
    from payroll.models import Payroll

    runs = list(Payroll.objects.exclude(status=Payroll.Status.CANCELLED).order_by("-year", "-month")[:6])
    runs.reverse()
    if not runs:
        return None
    top = nice_max(float(max(r.total_cost or 0 for r in runs)), whole=False)
    bars = []
    for r in runs:
        when = date(r.year, r.month, 1)
        bars.append({"label": month_label(when, "%b %y"), "full": month_label(when),
                     "value": r.total_cost or 0, "net": r.total_net or 0, "short": compact(r.total_cost),
                     "height": pct(float(r.total_cost or 0), top), "status": r.get_status_display(),
                     "pending": r.status == Payroll.Status.PENDING,
                     "url": reverse("payroll_detail", args=[r.pk])})
    return {"bars": bars, "ticks": ticks(top), "latest": runs[-1]}


def requests_section(user):
    from payments.models import PaymentRequest

    qs = PaymentRequest.objects.all()
    scope = gettext("Every payment request")
    if not (user.has_perm("payments.view_all_requests") or user.has_perm("payments.process_payment")):
        qs = qs.filter(Q(requested_by=user) | Q(participants=user)).distinct()
        scope = gettext("Requests you made or took part in")
    rows = {row["status"]: row for row in
            PaymentRequest.objects.filter(pk__in=qs.values("pk")).values("status")
            .annotate(n=Count("pk"), amount=Sum("amount"))}
    statuses = []
    total = 0
    for value, label in PaymentRequest.Status.choices:
        row = rows.get(value, {})
        n = row.get("n", 0)
        total += n
        statuses.append({"value": value, "label": label.split(" · ")[0], "count": n,
                         "amount": row.get("amount") or 0, "tone": PaymentRequest.TONES[value]})
    for s in statuses:
        s["share"] = pct(s["count"], total)
    return {"statuses": statuses, "total": total, "scope": scope}


def documents_section(user):
    from documents import services
    from documents.models import Confidentiality, Document

    listed = services.openable(user)
    by_category = {row["category"]: row["n"] for row in listed.values("category").annotate(n=Count("pk"))}
    total = sum(by_category.values())
    from documents.models import Category
    categories = sorted(
        ({"label": label, "value": by_category.get(value, 0), "url": f"{reverse('library')}?category={value}"}
         for value, label in Category.choices if by_category.get(value)),
        key=lambda c: -c["value"])
    top = max((c["value"] for c in categories), default=0)
    for c in categories:
        c["width"] = pct(c["value"], top)
        c["share_label"] = pct_label(c["value"], total)
    return {
        "total": total,
        "confidential": listed.filter(confidentiality=Confidentiality.CONFIDENTIAL).count(),
        "mine": Document.objects.filter(uploaded_by=user).count(),
        "categories": categories,
    }


def tasks_section(user):
    """What waits for this person, from the same counters as the sidebar badges."""
    from .navigation import BADGES

    items = [
        ("unread_notifications", gettext("Unread notifications"), "bell", "notifications", None, "indigo"),
        ("request_inbox", gettext("Payment requests to act on"), "send", "request_list", None, "amber"),
        ("access_inbox", gettext("Access requests to decide"), "key", "access_list", None, "teal"),
        ("approvals_new", gettext("Approvals waiting for you"), "shield", "approvals", "approver", "orange"),
        ("awaiting_payment", gettext("Requests & payroll payments to pay"), "banknote", "payment_queue",
         "payments.process_payment", "green"),
        ("leave_inbox", gettext("Leave requests to approve"), "calendar", "leave_approvals", "leave_approver", "amber"),
        ("certs_missing", gettext("Leave certificates to upload"), "file", "my_leaves", "if_any", "rose"),
        ("certs_to_check", gettext("Leave certificates to verify"), "file", "leave_certificates", "leaves.manage_leaves",
         "violet"),
        ("assets_attention", gettext("Asset services due"), "tool", "maintenance_list", "assets.view_asset", "teal"),
    ]
    tasks = []
    for badge, label, icon, url, perm, tone in items:
        if perm == "approver":
            from .approvals import can_open
            if not can_open(user):
                continue
        elif perm == "leave_approver":
            from leaves.services import could_approve
            if not could_approve(user):
                continue
        elif perm and perm != "if_any" and not user.has_perm(perm):
            continue
        count = BADGES[badge](user) or 0
        if perm == "if_any" and not count:
            continue
        tasks.append({"label": label, "icon": icon, "url": reverse(url), "tone": tone, "count": count})
    return tasks


def team_section(user, departments, today):
    """For a head of department: the people of their own department(s), and nobody else."""
    from core.models import CompanySettings
    from employees.models import Employee, LeadershipRank
    from leaves.models import LeaveRequest

    staff = Employee.objects.filter(department__in=departments)
    alert_days = CompanySettings.load().contract_alert_days  # as on the employee list
    soon = today + timedelta(days=alert_days)
    totals = staff.aggregate(
        total=Count("pk"),
        active=Count("pk", filter=Q(is_active=True)),
        year=Count("pk", filter=Q(date_joined__year=today.year)),
        ending=Count("pk", filter=Q(is_active=True, contract_end__range=(today, soon))),
    )
    total, active = totals["total"], totals["active"]
    away = {}
    for leave in LeaveRequest.objects.filter(employee__in=staff, status=LeaveRequest.Status.APPROVED,
                                             start_date__lte=today, end_date__gte=today).order_by("end_date"):
        away[leave.employee_id] = leave.end_date
    upcoming = list(LeaveRequest.objects.filter(
        employee__in=staff.filter(is_active=True), status=LeaveRequest.Status.APPROVED, start_date__gt=today,
        start_date__lte=today + timedelta(days=30)).select_related("employee").order_by("start_date"))
    # The employee list needs its own permission, and shows one department at a time.
    url = ""
    if len(departments) == 1 and user.has_perm("employees.view_employee"):
        url = f"{reverse('employee_list')}?department={departments[0].pk}"
    stats = [
        {"label": gettext("Department employees"), "value": total, "icon": "users", "tone": "indigo", "url": url,
         "note": gettext("{0} joined in {1}").format(totals["year"], today.year)},
        {"label": gettext("Active employees"), "value": active, "icon": "check", "tone": "green",
         "url": url and url + "&status=active", "note": gettext("{0} inactive").format(total - active)},
        {"label": gettext("On leave today"), "value": len(away), "icon": "calendar", "tone": "amber", "url": "",
         "note": gettext("{0} more in the next 30 days").format(len(upcoming))},
        {"label": gettext("Contracts ending soon"), "value": totals["ending"], "icon": "clock", "tone": "rose",
         "url": url and url + "&status=active&contract=expiring", "note": gettext("in the next {0} days").format(alert_days)},
    ]
    people = list(staff.order_by("-is_active", "first_name", "last_name"))
    for person in people:
        person.away_until = away.get(person.pk)
    ranks = [{"label": r.name, "value": r.n} for r in LeadershipRank.objects.annotate(
        n=Count("employees", filter=Q(employees__is_active=True, employees__department__in=departments)))
        .order_by("-level", "name") if r.n]
    no_rank = staff.filter(is_active=True, rank__isnull=True).count()
    if no_rank:
        ranks.append({"label": gettext("No rank"), "value": no_rank, "muted": True})
    top = max((r["value"] for r in ranks), default=0)
    for r in ranks:
        r["width"], r["share_label"] = pct(r["value"], top), pct_label(r["value"], active)
    return {"names": ", ".join(d.name for d in departments), "stats": stats, "people": people, "url": url,
            "upcoming": upcoming[:6], "ranks": ranks}


def personal_section(user, today):
    """For everyone else: their own notifications, payment requests and leave."""
    from core.models import Notification
    from leaves import services as leave
    from leaves.models import LeaveRequest
    from payments.models import PaymentRequest

    status = PaymentRequest.Status
    mine = PaymentRequest.objects.filter(requested_by=user)
    by = {r["status"]: r["n"] for r in mine.order_by().values("status").annotate(n=Count("pk"))}
    # Approved stays approved while the accountant pays it and once it is paid.
    approved = sum(by.get(s, 0) for s in (status.APPROVED, status.READY, status.SENDING, status.PAID))
    notes = Notification.objects.filter(recipient=user)
    unread = notes.filter(read_at__isnull=True).count()
    url = reverse("request_mine")
    stats = [
        {"label": gettext("Unread notifications"), "value": unread, "icon": "bell", "tone": "indigo",
         "url": reverse("notifications"), "note": gettext("{0} in all").format(notes.count())},
        {"label": gettext("Requests sent"), "value": sum(by.values()), "icon": "send", "tone": "blue", "url": url,
         "note": gettext("{0} under review").format(by.get(status.IN_REVIEW, 0))},
        {"label": gettext("Approved requests"), "value": approved, "icon": "check", "tone": "green", "url": url,
         "note": gettext("{0} already paid").format(by.get(status.PAID, 0))},
        {"label": gettext("Cancelled requests"), "value": by.get(status.CANCELLED, 0), "icon": "x", "tone": "rose",
         "url": f"{url}?status={status.CANCELLED}", "note": gettext("rejected or withdrawn")},
    ]
    balances = [b for b in leave.balances(user, today.year) if b["limited"]][:5]
    for b in balances:
        b["left"] = max(b["available"], 0)
        b["width"] = min(100, pct(float(b["left"]), float(b["entitled"])))
    next_leave = (LeaveRequest.objects.filter(employee=user, status=LeaveRequest.Status.APPROVED, end_date__gte=today)
                  .select_related("leave_type").order_by("start_date").first())
    holidays = leave.holidays_between(today, today + timedelta(days=366))
    holiday = min(holidays.items(), default=None)
    return {
        "stats": stats, "notifications": list(notes.select_related("actor")[:5]),
        "requests": [{"obj": r, "status": r.get_status_display().split(" · ")[0], "tone": PaymentRequest.TONES[r.status]}
                     for r in mine.order_by("-created_at", "-pk")[:5]],
        "balances": balances, "leave": next_leave,
        "holiday": {"date": holiday[0], "name": holiday[1]} if holiday else None,
    }


def build(user):
    """What a person sees follows from their permissions and the department they head:
    directors and HR the whole company; accountants payments, payroll and cash; a head of
    department their own people; everyone else a page about themselves."""
    from employees.scope import headed_departments, sees_company

    today = timezone.localdate()
    hour = timezone.localtime().hour
    context = {
        "today": today,
        "greeting": gettext("Good morning") if hour < 12 else gettext("Good afternoon") if hour < 17 else gettext("Good evening"),
        "tasks": tasks_section(user),
    }
    context["waiting"] = sum(t["count"] for t in context["tasks"])
    company = sees_company(user)
    finance = any(user.has_perm(p) for p in FINANCE)
    context["work"] = company or finance
    if context["work"]:
        context["cash"] = cash_section(user, today)
        if user.has_perm("payroll.view_payroll"):
            context["payroll"] = payroll_section()
        if company or user.has_perm("payments.process_payment"):
            context["requests"] = requests_section(user)
    if company:
        context["people"] = people_section(today)
        context["documents"] = documents_section(user)
        return context
    departments = headed_departments(user, today)
    if departments:
        context["team"] = team_section(user, departments, today)
    elif not finance:
        context["personal"] = personal_section(user, today)
    return context
