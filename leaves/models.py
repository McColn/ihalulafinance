"""
Leaves: types and their yearly days (Settings), the approval flow (Settings), each
employee's requests, and the balance that comes out of them.

* LeaveType      – Annual, Sick, Maternity… with days per year, how days are counted,
                   whether a signed certificate is needed, and carry-over.
* LeaveFlowStep  – the approval flow, in order: supervisor, head of department, a rank,
                   a role or a named person. A step with nobody to act is passed over.
* PublicHoliday  – not counted when a type counts working days.
* LeaveRequest   – one application, its current step, and (sick leave) its certificate.
* LeaveStep      – the minutes: who approved, changed the type, rejected, uploaded…
* LeaveAdjustment – HR corrections and opening balances, plus or minus days.
"""
import os
import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

from documents.storage import private_storage
from employees.models import TONES, LeadershipRank
from django.utils.translation import gettext_lazy
from django.utils.translation import gettext


class LeaveType(models.Model):
    class Count(models.TextChoices):
        WORKING = "working", gettext_lazy("Working days (Mon–Fri, holidays excluded)")
        CALENDAR = "calendar", gettext_lazy("Calendar days (every day counts)")

    class For(models.TextChoices):
        ANYONE = "", gettext_lazy("Everyone")
        FEMALE = "female", gettext_lazy("Women only")
        MALE = "male", gettext_lazy("Men only")

    name = models.CharField(max_length=60, unique=True)
    code = models.CharField(max_length=8, unique=True, help_text=gettext_lazy("Short code, e.g. AL, SL."))
    color = models.CharField(max_length=12, choices=TONES, default="indigo")
    days_per_year = models.PositiveSmallIntegerField(
        gettext_lazy("Days per year"), null=True, blank=True, validators=[MaxValueValidator(366)],
        help_text=gettext_lazy("Leave empty for no limit (e.g. unpaid leave)."))
    count = models.CharField(gettext_lazy("How days are counted"), max_length=10, choices=Count.choices, default=Count.WORKING)
    paid = models.BooleanField(gettext_lazy("Paid leave"), default=True)
    needs_certificate = models.BooleanField(
        gettext_lazy("Needs a signed certificate"), default=False,
        help_text=gettext_lazy("The employee downloads a form, has it signed (e.g. by a doctor) and uploads it for verification."))
    certificate_label = models.CharField(gettext_lazy("Certificate name"), max_length=60, blank=True, default="Medical certificate")
    available_to = models.CharField(gettext_lazy("Who may take it"), max_length=8, choices=For.choices, blank=True, default="")
    carry_over = models.PositiveSmallIntegerField(
        gettext_lazy("Days carried to next year"), default=0, help_text=gettext_lazy("Unused days that move to the next year, at most."))
    max_per_request = models.PositiveSmallIntegerField(gettext_lazy("Most days in one request"), null=True, blank=True)
    notice_days = models.PositiveSmallIntegerField(gettext_lazy("Days of notice"), default=0,
                                                   help_text=gettext_lazy("How many days before it starts it must be asked for."))
    allow_backdated = models.BooleanField(gettext_lazy("May be asked for after it started"), default=False,
                                          help_text=gettext_lazy("E.g. sick leave, asked for on return."))
    is_active = models.BooleanField(gettext_lazy("In use"), default=True)
    order = models.PositiveSmallIntegerField(default=0)
    description = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["order", "name"]
        permissions = [
            ("view_all_leaves", "See every leave request and every balance"),
            ("manage_leaves", "HR: verify certificates, adjust balances and act on any leave request"),
            ("manage_leave_settings", "Leave settings: leave types, approval flow and public holidays"),
        ]

    def __str__(self):
        return self.name

    @property
    def limited(self):
        return self.days_per_year is not None


class LeaveFlowStep(models.Model):
    class Kind(models.TextChoices):
        SUPERVISOR = "supervisor", gettext_lazy("The employee's supervisor (reports to)")
        HEAD = "head", gettext_lazy("Head of the employee's department")
        RANK = "rank", gettext_lazy("A leadership rank")
        ROLE = "role", gettext_lazy("Anyone with a role (e.g. HR)")
        PERSON = "person", gettext_lazy("A named person")

    order = models.PositiveSmallIntegerField(default=1)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    rank = models.ForeignKey(LeadershipRank, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    role = models.ForeignKey(Group, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
                               related_name="+")
    label = models.CharField(gettext_lazy("Shown as"), max_length=60, blank=True, help_text=gettext_lazy("E.g. Supervisor, HR. Optional."))

    class Meta:
        ordering = ["order", "pk"]

    def __str__(self):
        return self.title

    @property
    def title(self):
        if self.label:
            return self.label
        if self.kind == self.Kind.RANK and self.rank:
            return self.rank.name
        if self.kind == self.Kind.ROLE and self.role:
            return self.role.name
        if self.kind == self.Kind.PERSON and self.person:
            return self.person.full_name
        return {"supervisor": gettext("Supervisor"), "head": gettext("Head of department")}.get(self.kind, self.get_kind_display())


class PublicHoliday(models.Model):
    date = models.DateField()
    name = models.CharField(max_length=80)
    every_year = models.BooleanField(gettext_lazy("Same date every year"), default=True)

    class Meta:
        ordering = ["date__month", "date__day"]

    def __str__(self):
        return f"{self.name} ({self.date:%d %b})"


def certificate_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"leaves/{timezone.now():%Y/%m}/{uuid.uuid4().hex}{ext}"


class LeaveRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("Waiting for approval")
        APPROVED = "approved", gettext_lazy("Approved")
        REJECTED = "rejected", gettext_lazy("Rejected")
        CANCELLED = "cancelled", gettext_lazy("Cancelled")

    class Certificate(models.TextChoices):
        NONE = "", gettext_lazy("Not needed")
        AWAITING = "awaiting", gettext_lazy("To upload")
        UPLOADED = "uploaded", gettext_lazy("Uploaded · to verify")
        VERIFIED = "verified", gettext_lazy("Verified")
        REJECTED = "rejected", gettext_lazy("Rejected · upload again")

    TONES = {"pending": "amber", "approved": "green", "rejected": "rose", "cancelled": "slate"}
    CERT_TONES = {"awaiting": "rose", "uploaded": "amber", "verified": "green", "rejected": "rose"}

    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="leave_requests")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="requests")
    requested_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="+",
                                       help_text=gettext_lazy("What the employee asked for, if an approver changed it."))
    start_date = models.DateField()
    end_date = models.DateField()
    days = models.DecimalField(max_digits=6, decimal_places=1, validators=[MinValueValidator(Decimal("0.5"))])
    reason = models.TextField(blank=True)
    contact = models.CharField(gettext_lazy("Contact while away"), max_length=120, blank=True)
    handover_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+", verbose_name=gettext_lazy("Work handed over to"))
    attachment = models.FileField(gettext_lazy("Supporting document"), upload_to=certificate_path, storage=private_storage,
                                  blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    step = models.ForeignKey(LeaveFlowStep, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                             help_text=gettext_lazy("The step waiting to act."))
    step_order = models.PositiveSmallIntegerField(default=0)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    participants = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)

    certificate_status = models.CharField(max_length=10, choices=Certificate.choices, blank=True, default="")
    certificate = models.FileField(upload_to=certificate_path, storage=private_storage, blank=True)
    certificate_uploaded_at = models.DateTimeField(null=True, blank=True)
    certificate_checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                               blank=True, related_name="+")
    certificate_checked_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date", "-pk"]

    def __str__(self):
        return f"{self.number} · {self.employee}"

    def get_absolute_url(self):
        return reverse("leave_detail", args=[self.pk])

    @property
    def number(self):
        return f"LV-{self.created_at:%Y}-{self.pk:04d}" if self.pk and self.created_at else "LV-new"

    @property
    def tone(self):
        return self.TONES.get(self.status, "slate")

    @property
    def certificate_tone(self):
        return self.CERT_TONES.get(self.certificate_status, "slate")

    @property
    def is_open(self):
        return self.status == self.Status.PENDING

    @property
    def type_changed(self):
        return self.requested_type_id != self.leave_type_id

    @property
    def certificate_missing(self):
        return self.certificate_status in (self.Certificate.AWAITING, self.Certificate.REJECTED) \
            and self.status in (self.Status.PENDING, self.Status.APPROVED)

    @property
    def is_current(self):
        today = timezone.localdate()
        return self.status == self.Status.APPROVED and self.start_date <= today <= self.end_date

    @property
    def return_date(self):
        """The first working day after the leave."""
        day = self.end_date + timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        return day

    @staticmethod
    def name_of(file):
        return file.name.rsplit("/", 1)[-1] if file else ""


class LeaveStep(models.Model):
    """One minute on a leave request."""

    class Action(models.TextChoices):
        SUBMITTED = "submitted", gettext_lazy("Applied")
        FORWARDED = "forwarded", gettext_lazy("Approved · passed on")
        APPROVED = "approved", gettext_lazy("Approved")
        REJECTED = "rejected", gettext_lazy("Rejected")
        CANCELLED = "cancelled", gettext_lazy("Cancelled")
        TYPE = "type", gettext_lazy("Changed the leave type")
        CERT_UPLOADED = "cert_up", gettext_lazy("Certificate uploaded")
        CERT_VERIFIED = "cert_ok", gettext_lazy("Certificate verified")
        CERT_REJECTED = "cert_no", gettext_lazy("Certificate rejected")

    TONES = {"submitted": "indigo", "forwarded": "blue", "approved": "green", "rejected": "rose",
             "cancelled": "slate", "type": "violet", "cert_up": "teal", "cert_ok": "green", "cert_no": "rose"}
    ICONS = {"submitted": "calendar", "forwarded": "send", "approved": "check", "rejected": "x",
             "cancelled": "x", "type": "sliders", "cert_up": "upload", "cert_ok": "check", "cert_no": "alert"}

    request = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE, related_name="steps")
    action = models.CharField(max_length=10, choices=Action.choices)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    acting_for = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    step_title = models.CharField(max_length=60, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    @property
    def tone(self):
        return self.TONES.get(self.action, "slate")

    @property
    def icon(self):
        return self.ICONS.get(self.action, "note")


class LeaveAdjustment(models.Model):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="leave_adjustments")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.CASCADE, related_name="adjustments")
    year = models.PositiveSmallIntegerField()
    days = models.DecimalField(max_digits=6, decimal_places=1,
                               help_text=gettext_lazy("Plus to add days (e.g. opening balance), minus to take them away."))
    reason = models.CharField(max_length=200)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


def year_bounds(year):
    return date(year, 1, 1), date(year, 12, 31)
