"""
The leave workflow and balances.

Flow (Settings -> Leave approval flow): the steps act in order. For each request the
system finds who can act at the next step for *that employee* (their supervisor, the
head of their department, holders of a rank, a role, a named person — or whoever acts
for them while they are away). A step with nobody, or only the applicant, is passed
over. With no step at all, HR (the "manage leaves" permission) decides.

Any approver may count the leave against another type (e.g. when the annual days are
used up). The last step approves for good, and only if the type has enough days left.

Balance for a year = days per year + days carried from last year + adjustments
                     − approved days − days waiting for approval.
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.db import transaction
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils import timezone

from core.notify import notify
from employees import ranks
from employees.models import Employee

from .models import LeaveAdjustment, LeaveFlowStep, LeaveRequest, LeaveStep, LeaveType, PublicHoliday
from django.utils.translation import gettext
from core.dates import local_date

Status, Action, Cert = LeaveRequest.Status, LeaveStep.Action, LeaveRequest.Certificate
MANAGE = "leaves.manage_leaves"
ZERO = Decimal("0")


class NotAllowed(Exception):
    pass


# ================================================================ counting days
def holidays_between(start, end):
    found = {}
    for h in PublicHoliday.objects.all():
        if h.every_year:
            for year in range(start.year, end.year + 1):
                try:
                    day = h.date.replace(year=year)
                except ValueError:
                    continue
                if start <= day <= end:
                    found[day] = h.name
        elif start <= h.date <= end:
            found[h.date] = h.name
    return found


def count_days(leave_type, start, end):
    if not start or not end or end < start:
        return ZERO
    total = (end - start).days + 1
    if leave_type.count == LeaveType.Count.CALENDAR:
        return Decimal(total)
    off = holidays_between(start, end)
    n = sum(1 for i in range(total) if (start + timedelta(days=i)).weekday() < 5
            and (start + timedelta(days=i)) not in off)
    return Decimal(n)


# ================================================================ balances
def types_for(employee):
    """Leave types this person may take."""
    qs = LeaveType.objects.filter(is_active=True)
    gender = getattr(employee, "gender", "")
    return [t for t in qs if not t.available_to or t.available_to == gender]


def _used(employee, leave_type, year, status, exclude=None):
    qs = LeaveRequest.objects.filter(employee=employee, leave_type=leave_type, status=status,
                                     start_date__year=year)
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return qs.aggregate(t=Sum("days"))["t"] or ZERO


def _adjusted(employee, leave_type, year):
    return (LeaveAdjustment.objects.filter(employee=employee, leave_type=leave_type, year=year)
            .aggregate(t=Sum("days"))["t"] or ZERO)


def balance(employee, leave_type, year=None, exclude=None):
    """The figures of one type for one year (exclude: leave a request out, e.g. the one being approved)."""
    year = year or timezone.localdate().year
    taken = _used(employee, leave_type, year, Status.APPROVED, exclude)
    pending = _used(employee, leave_type, year, Status.PENDING, exclude)
    adjusted = _adjusted(employee, leave_type, year)
    out = {"type": leave_type, "year": year, "taken": taken, "pending": pending, "adjusted": adjusted,
           "limited": leave_type.limited, "entitled": None, "carried": ZERO, "available": None, "percent": 0}
    if not leave_type.limited:
        return out
    carried = ZERO
    if leave_type.carry_over:
        joined = getattr(employee, "date_joined", None)
        if not joined or joined.year < year:
            last = (Decimal(leave_type.days_per_year) + _adjusted(employee, leave_type, year - 1)
                    - _used(employee, leave_type, year - 1, Status.APPROVED))
            carried = max(ZERO, min(Decimal(leave_type.carry_over), last))
    entitled = Decimal(leave_type.days_per_year) + carried + adjusted
    available = entitled - taken - pending
    out.update(entitled=entitled, carried=carried, available=available,
               percent=int(min(100, max(0, (taken + pending) / entitled * 100))) if entitled > 0 else 100)
    return out


def balances(employee, year=None):
    return [balance(employee, t, year) for t in types_for(employee)]


# ================================================================ who acts
def _with_acting(people):
    """People plus whoever acts for them today: [(person, acting_for)]. Away leaders are replaced."""
    away = {a.leader_id: a for a in ranks.current_actings()}
    out = []
    for p in people:
        if p is None or not p.is_active:
            continue
        if p.pk in away:
            out.append((away[p.pk].acting, p))
        else:
            out.append((p, None))
    return out


def managers():
    perm = Permission.objects.filter(content_type__app_label="leaves", codename="manage_leaves").first()
    q = Q(is_superuser=True)
    if perm:
        q |= Q(groups__permissions=perm) | Q(user_permissions=perm)
    return list(Employee.objects.filter(q, is_active=True).distinct())


def approvers(step, employee):
    """Who may act at this step for this employee: [(person, acting_for)], the employee left out."""
    K = LeaveFlowStep.Kind
    if step is None:  # no flow set, or nobody on it: HR decides
        found = [(p, None) for p in managers()]
    elif step.kind == K.SUPERVISOR:
        found = _with_acting([employee.manager])
    elif step.kind == K.HEAD:
        found = _with_acting([employee.department.head if employee.department_id else None])
    elif step.kind == K.RANK and step.rank_id:
        found = ranks.holders(step.rank, employee.department_id)
    elif step.kind == K.ROLE and step.role_id:
        found = _with_acting(list(Employee.objects.filter(groups=step.role, is_active=True)))
    elif step.kind == K.PERSON:
        found = _with_acting([step.person])
    else:
        found = []
    seen, out = set(), []
    for person, acting_for in found:
        if person.pk != employee.pk and person.pk not in seen:
            seen.add(person.pk)
            out.append((person, acting_for))
    return out


def next_step(employee, after=0):
    """The next step after `after` that has someone to act: (step, approvers), or (None, HR) at the end."""
    for step in LeaveFlowStep.objects.filter(order__gt=after).select_related("rank", "role", "person"):
        people = approvers(step, employee)
        if people:
            return step, people
    return None, []


def waiting_on(req):
    """Who can act on a pending request now: [(person, acting_for)]."""
    if req.status != Status.PENDING:
        return []
    if req.step_id is None:
        return approvers(None, req.employee)
    return approvers(req.step, req.employee)


def acting_for(user, req):
    for person, stand_in_for in waiting_on(req):
        if person.pk == user.pk:
            return stand_in_for
    return None


def can_act(user, req):
    if req.status != Status.PENDING or user.pk == req.employee_id:
        return False
    if any(p.pk == user.pk for p, _ in waiting_on(req)):
        return True
    return user.has_perm(MANAGE)


def step_title(req):
    return req.step.title if req.step_id else "HR"


def is_final(req):
    """No step with anyone after the current one."""
    if req.step_id is None:
        return True
    step, _ = next_step(req.employee, req.step_order)
    return step is None


def can_see(user, req):
    if user.pk == req.employee_id or user.has_perm("leaves.view_all_leaves") or user.has_perm(MANAGE):
        return True
    return req.participants.filter(pk=user.pk).exists() or can_act(user, req)


def inbox(user):
    """Pending requests this person can act on (as approver or acting)."""
    pending = (LeaveRequest.objects.filter(status=Status.PENDING).exclude(employee=user)
               .select_related("employee", "employee__department", "employee__manager", "leave_type", "step",
                               "step__rank", "step__role", "step__person"))
    return [r for r in pending if any(p.pk == user.pk for p, _ in waiting_on(r))]


def certificates_to_upload(user):
    return LeaveRequest.objects.filter(employee=user, certificate_status__in=[Cert.AWAITING, Cert.REJECTED],
                                       status__in=[Status.PENDING, Status.APPROVED])


def certificates_to_check():
    return LeaveRequest.objects.filter(certificate_status=Cert.UPLOADED).exclude(status=Status.CANCELLED)


def away_on(day=None):
    day = day or timezone.localdate()
    return (LeaveRequest.objects.filter(status=Status.APPROVED, start_date__lte=day, end_date__gte=day)
            .select_related("employee", "employee__department", "leave_type"))


# ================================================================ applying
def _url(req):
    return reverse("leave_detail", args=[req.pk])


def _tell_approvers(req, people, actor, verb):
    notify([p for p, _ in people], f"{req.employee.full_name} {verb} {req.days:g} day{'s' if req.days != 1 else ''} "
                                   f"of {req.leave_type.name.lower()} ({req.start_date:%d %b} – {req.end_date:%d %b}). "
                                   "Please approve or reject.", _url(req), actor, icon="calendar", tone="amber")


def check(employee, leave_type, start, end, exclude=None, by_hr=False):
    """The days, or NotAllowed with the reason. A shortage is not an error here: it is a warning."""
    if leave_type is None or not leave_type.is_active:
        raise NotAllowed(gettext("Choose a leave type."))
    if leave_type not in types_for(employee):
        raise NotAllowed(gettext("{0} is for {1}.").format(leave_type.name, leave_type.get_available_to_display().lower()))
    if not start or not end:
        raise NotAllowed(gettext("Choose the first and the last day."))
    if end < start:
        raise NotAllowed(gettext("The last day is before the first day."))
    today = timezone.localdate()
    if not by_hr:
        if start < today and not leave_type.allow_backdated:
            raise NotAllowed(gettext("{0} cannot start in the past.").format(leave_type.name))
        if leave_type.notice_days and start >= today and (start - today).days < leave_type.notice_days:
            raise NotAllowed(gettext("{0} must be asked for {1} days before it starts.").format(leave_type.name, leave_type.notice_days))
    days = count_days(leave_type, start, end)
    if days <= 0:
        raise NotAllowed(gettext("These dates have no working days (weekends and public holidays are not counted)."))
    if leave_type.max_per_request and days > leave_type.max_per_request:
        raise NotAllowed(gettext("At most {0} days of {1} in one request.").format(leave_type.max_per_request, leave_type.name.lower()))
    clash = LeaveRequest.objects.filter(employee=employee, status__in=[Status.PENDING, Status.APPROVED],
                                        start_date__lte=end, end_date__gte=start)
    if exclude is not None:
        clash = clash.exclude(pk=exclude.pk)
    other = clash.first()
    if other:
        raise NotAllowed(gettext("These dates overlap {0} ({1}, {2:%d %b} – {3:%d %b}).").format(other.number, other.leave_type.name, local_date(other.start_date), local_date(other.end_date)))
    return days


def shortage(employee, leave_type, days, year, exclude=None):
    """Days missing for this request (0 if enough)."""
    b = balance(employee, leave_type, year, exclude=exclude)
    if b["available"] is None:
        return ZERO
    return max(ZERO, days - b["available"])


@transaction.atomic
def apply(employee, leave_type, start, end, reason="", contact="", handover_to=None, attachment=None, by=None):
    by = by or employee
    days = check(employee, leave_type, start, end, by_hr=by.pk != employee.pk and by.has_perm(MANAGE))
    req = LeaveRequest.objects.create(
        employee=employee, leave_type=leave_type, requested_type=leave_type, start_date=start, end_date=end,
        days=days, reason=reason, contact=contact, handover_to=handover_to, attachment=attachment or "",
        certificate_status=Cert.AWAITING if leave_type.needs_certificate else Cert.NONE)
    note = reason
    if by.pk != employee.pk:
        note = f"Recorded by {by.full_name}." + (f" {reason}" if reason else "")
    LeaveStep.objects.create(request=req, action=Action.SUBMITTED, author=by, note=note)
    step, people = next_step(employee)
    if step is None:
        people = approvers(None, employee)
    req.step, req.step_order = step, step.order if step else 0
    req.save(update_fields=["step", "step_order"])
    req.participants.add(employee, by, *[p for p, _ in people])
    transaction.on_commit(lambda: _tell_approvers(req, people, by, "asks for"))
    if leave_type.needs_certificate:
        transaction.on_commit(lambda: notify(
            [employee], f"Download the {leave_type.certificate_label.lower()} form for {req.number}, have it signed "
                        "and upload it.", _url(req) + "#certificate", by, icon="file", tone="rose"))
    return req


# ================================================================ deciding
def change_type(req, user, new_type, note=""):
    """Count the leave against another type (days recounted the new type's way)."""
    if new_type == req.leave_type:
        return req
    days = check(req.employee, new_type, req.start_date, req.end_date, exclude=req, by_hr=True)
    old = req.leave_type
    req.leave_type, req.days = new_type, days
    if new_type.needs_certificate and not req.certificate_status:
        req.certificate_status = Cert.AWAITING
    elif not new_type.needs_certificate and req.certificate_status in (Cert.AWAITING, Cert.REJECTED):
        req.certificate_status = Cert.NONE
    req.save(update_fields=["leave_type", "days", "certificate_status", "updated_at"])
    LeaveStep.objects.create(request=req, action=Action.TYPE, author=user, acting_for=acting_for(user, req),
                             step_title=step_title(req),
                             note=f"{old.name} → {new_type.name} ({days:g} days)." + (f" {note}" if note else ""))
    return req


def approve(req, user, note="", new_type=None):
    if not can_act(user, req):
        raise NotAllowed(gettext("You cannot act on this leave request."))
    with transaction.atomic():
        req = LeaveRequest.objects.select_for_update().get(pk=req.pk)
        if req.status != Status.PENDING:
            raise NotAllowed(gettext("This request has already been decided."))
        stand_in = acting_for(user, req)
        title = step_title(req)
        if new_type is not None and new_type != req.leave_type:
            change_type(req, user, new_type, "")
        final = is_final(req)
        if final:
            short = shortage(req.employee, req.leave_type, req.days, req.start_date.year, exclude=req)
            if short:
                b = balance(req.employee, req.leave_type, req.start_date.year, exclude=req)
                raise NotAllowed(gettext("Not enough {0}: {1:g} days left, {2:g} asked. Count it against another leave type, or reject it.").format(req.leave_type.name.lower(), b['available'], req.days))
            LeaveStep.objects.create(request=req, action=Action.APPROVED, author=user, acting_for=stand_in,
                                     step_title=title, note=note)
            req.status, req.step, req.decided_by, req.decided_at = Status.APPROVED, None, user, timezone.now()
            req.save(update_fields=["status", "step", "decided_by", "decided_at", "updated_at"])
            req.participants.add(user)
        else:
            step, people = next_step(req.employee, req.step_order)
            LeaveStep.objects.create(request=req, action=Action.FORWARDED, author=user, acting_for=stand_in,
                                     step_title=title, note=note)
            req.step, req.step_order = step, step.order
            req.save(update_fields=["step", "step_order", "updated_at"])
            req.participants.add(user, *[p for p, _ in people])
    if final:
        changed = f" (counted as {req.leave_type.name.lower()})" if req.type_changed else ""
        notify([req.employee], f"Your leave {req.number} was approved{changed}: {req.days:g} days, "
                               f"{req.start_date:%d %b} – {req.end_date:%d %b}.", _url(req), user,
               icon="check", tone="green")
        if req.handover_to_id and req.handover_to_id != user.pk:
            notify([req.handover_to], f"{req.employee.full_name} is on leave {req.start_date:%d %b} – "
                                      f"{req.end_date:%d %b} and handed their work over to you.", _url(req), user,
                   icon="calendar", tone="blue")
    else:
        _tell_approvers(req, people, user, "asks for")
    return req


def reject(req, user, reason):
    reason = (reason or "").strip()
    if not reason:
        raise NotAllowed(gettext("Give a reason."))
    if not can_act(user, req):
        raise NotAllowed(gettext("You cannot act on this leave request."))
    with transaction.atomic():
        LeaveStep.objects.create(request=req, action=Action.REJECTED, author=user, acting_for=acting_for(user, req),
                                 step_title=step_title(req), note=reason)
        req.status, req.step, req.decided_by, req.decided_at = Status.REJECTED, None, user, timezone.now()
        req.save(update_fields=["status", "step", "decided_by", "decided_at", "updated_at"])
    notify([req.employee], f"Your leave {req.number} was rejected by {user.full_name}: {reason}", _url(req), user,
           icon="x", tone="rose")
    return req


def can_cancel(user, req):
    if req.status == Status.PENDING:
        return user.pk == req.employee_id or user.has_perm(MANAGE)
    if req.status == Status.APPROVED:
        return user.has_perm(MANAGE) or (user.pk == req.employee_id and req.start_date > timezone.localdate())
    return False


def cancel(req, user, reason=""):
    if not can_cancel(user, req):
        raise NotAllowed(gettext("This leave can no longer be cancelled."))
    with transaction.atomic():
        LeaveStep.objects.create(request=req, action=Action.CANCELLED, author=user, note=reason)
        req.status, req.step = Status.CANCELLED, None
        req.save(update_fields=["status", "step", "updated_at"])
    others = [p for p in req.participants.all() if p.pk != user.pk]
    notify(others, f"{req.number} ({req.employee.full_name}, {req.leave_type.name.lower()}) was cancelled"
                   f"{': ' + reason if reason else ''}.", _url(req), user, icon="x", tone="slate")
    return req


# ================================================================ certificate (e.g. sick leave)
def can_upload_certificate(user, req):
    return (req.certificate_status in (Cert.AWAITING, Cert.REJECTED, Cert.UPLOADED)
            and req.status in (Status.PENDING, Status.APPROVED)
            and (user.pk == req.employee_id or user.has_perm(MANAGE)))


def upload_certificate(req, user, file, note=""):
    if not can_upload_certificate(user, req):
        raise NotAllowed(gettext("You cannot upload a certificate for this leave."))
    if not file:
        raise NotAllowed(gettext("Choose the signed certificate to upload."))
    with transaction.atomic():
        req.certificate, req.certificate_uploaded_at = file, timezone.now()
        req.certificate_status = Cert.UPLOADED
        req.certificate_checked_by, req.certificate_checked_at = None, None
        req.save()
        LeaveStep.objects.create(request=req, action=Action.CERT_UPLOADED, author=user, note=note)
    hr = [p for p in managers() if p.pk != user.pk]
    notify(hr, f"{req.employee.full_name} uploaded the signed {req.leave_type.certificate_label.lower()} for "
               f"{req.number}. Please verify it.", _url(req) + "#certificate", user, icon="file", tone="amber")
    return req


def can_check_certificate(user, req):
    return req.certificate_status == Cert.UPLOADED and user.has_perm(MANAGE) and user.pk != req.employee_id


def check_certificate(req, user, ok, note=""):
    if not can_check_certificate(user, req):
        raise NotAllowed(gettext("You cannot verify this certificate."))
    if not ok and not note.strip():
        raise NotAllowed(gettext("Say why the certificate is not accepted."))
    with transaction.atomic():
        req.certificate_status = Cert.VERIFIED if ok else Cert.REJECTED
        req.certificate_checked_by, req.certificate_checked_at = user, timezone.now()
        req.save(update_fields=["certificate_status", "certificate_checked_by", "certificate_checked_at",
                                "updated_at"])
        LeaveStep.objects.create(request=req, action=Action.CERT_VERIFIED if ok else Action.CERT_REJECTED,
                                 author=user, note=note)
    if ok:
        notify([req.employee], f"Your {req.leave_type.certificate_label.lower()} for {req.number} was verified.",
               _url(req), user, icon="check", tone="green")
    else:
        notify([req.employee], f"Your {req.leave_type.certificate_label.lower()} for {req.number} was not accepted: "
                               f"{note}. Upload it again.", _url(req) + "#certificate", user, icon="alert", tone="rose")
    return req


def adjust(employee, leave_type, year, days, reason, user):
    if not days:
        raise NotAllowed(gettext("Enter the days to add (or minus to take away)."))
    if not (reason or "").strip():
        raise NotAllowed(gettext("Give a reason for the adjustment."))
    return LeaveAdjustment.objects.create(employee=employee, leave_type=leave_type, year=year, days=days,
                                          reason=reason.strip(), created_by=user)



def could_approve(user):
    """Whether this person can ever be asked to approve a leave (for the menu)."""
    if user.has_perm(MANAGE) or Employee.objects.filter(manager=user, is_active=True).exists():
        return True
    if ranks.is_leader(user) or ranks.acting_leaders(user):
        return True
    for step in LeaveFlowStep.objects.all():
        if step.kind == LeaveFlowStep.Kind.PERSON and step.person_id == user.pk:
            return True
        if step.kind == LeaveFlowStep.Kind.ROLE and step.role_id and user.groups.filter(pk=step.role_id).exists():
            return True
    return bool(inbox(user))
