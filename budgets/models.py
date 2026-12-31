"""
Budgets: what each department plans to spend in a budget period, and how much of it is used.

A budget period (e.g. FY 2026/27) holds budget items: one department, one kind
of spending and a planned amount. Every payment request is charged to one
item. While a request is open its amount is *reserved* on the item; once paid
it is *used*; a cancelled request gives its amount back. Nobody can request
more than is left on an item: when an item runs out, someone with the
"adjust budget" right (an accountant) adds funds to it, and each addition or
reduction is kept with its reason, so the budget can always be traced back to
the plan.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy

ZERO = Decimal("0")


class BudgetPeriod(models.Model):
    name = models.CharField(max_length=60, unique=True, help_text=gettext_lazy("e.g. FY 2026/27"))
    start_date = models.DateField(gettext_lazy("From"))
    end_date = models.DateField(gettext_lazy("To"))
    is_closed = models.BooleanField(gettext_lazy("Closed"), default=False,
                                    help_text=gettext_lazy("A closed period takes no new payment requests."))
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start_date"]
        permissions = [
            ("view_budget", "Can see budgets and how much is used"),
            ("manage_budget", "Can plan budget periods and budget items"),
            ("adjust_budget", "Can add or reduce funds on budget items"),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        if self.start_date and self.end_date:
            if self.end_date < self.start_date:
                raise ValidationError({"end_date": "The period must end after it starts."})
            clash = BudgetPeriod.objects.filter(start_date__lte=self.end_date, end_date__gte=self.start_date)
            if self.pk:
                clash = clash.exclude(pk=self.pk)
            if clash.exists():
                raise ValidationError(gettext("These dates overlap {0}. Budget periods cannot overlap.").format(clash.first().name))

    @property
    def state(self):
        today = timezone.localdate()
        if self.is_closed:
            return "closed"
        if today < self.start_date:
            return "upcoming"
        if today > self.end_date:
            return "ended"
        return "open"

    STATE_LABELS = {"open": gettext_lazy("Open"), "upcoming": gettext_lazy("Upcoming"), "ended": gettext_lazy("Ended"), "closed": gettext_lazy("Closed")}
    STATE_TONES = {"open": "green", "upcoming": "blue", "ended": "slate", "closed": "slate"}

    @property
    def state_label(self):
        return self.STATE_LABELS[self.state]

    @property
    def state_tone(self):
        return self.STATE_TONES[self.state]

    @property
    def takes_requests(self):
        return self.state == "open"


class BudgetLine(models.Model):
    """A budget item: what one department may spend on one thing in a period."""
    period = models.ForeignKey(BudgetPeriod, on_delete=models.CASCADE, related_name="lines")
    department = models.ForeignKey("employees.Department", on_delete=models.PROTECT, related_name="budget_lines")
    name = models.CharField(gettext_lazy("Budget item"), max_length=120, help_text=gettext_lazy("e.g. Office supplies, Staff travel"))
    category = models.CharField(gettext_lazy("Kind of spending"), max_length=20, default="other",
                                help_text=gettext_lazy("Requests charged to this item are recorded as this kind of expense."))
    planned = models.DecimalField(gettext_lazy("Planned amount"), max_digits=16, decimal_places=2,
                                  validators=[MinValueValidator(ZERO)])
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["department__name", "name"]
        constraints = [models.UniqueConstraint(fields=["period", "department", "name"], name="unique_budget_item")]

    def __str__(self):
        return f"{self.name} · {self.department}"

    def get_absolute_url(self):
        return reverse("budget_line", args=[self.pk])

    @property
    def category_label(self):
        from payments.models import PaymentRequest
        return dict(PaymentRequest.Category.choices).get(self.category, self.category)

    # The figures below come from budgets.services.with_figures(), which annotates
    # added, used and reserved; without it they count as zero.
    def _n(self, name):
        return getattr(self, name, None) or ZERO

    @property
    def added_amount(self):
        return self._n("added")

    @property
    def used_amount(self):
        return self._n("used")

    @property
    def reserved_amount(self):
        return self._n("reserved")

    @property
    def total(self):
        """The budget now: planned plus every addition (less reductions)."""
        return self.planned + self.added_amount

    @property
    def available(self):
        """What new requests may still take."""
        return self.total - self.used_amount - self.reserved_amount

    @property
    def balance(self):
        """The difference margin: budget less what was actually paid."""
        return self.total - self.used_amount

    @property
    def used_pct(self):
        if self.total <= 0:
            return 100 if (self.used_amount or self.reserved_amount) else 0
        return min(100, round(self.used_amount / self.total * 100))

    @property
    def taken_pct(self):
        """Used and reserved together, as a share of the budget (for the bar)."""
        if self.total <= 0:
            return 100 if (self.used_amount or self.reserved_amount) else 0
        return min(100, round((self.used_amount + self.reserved_amount) / self.total * 100))

    @property
    def left_pct(self):
        return 100 - self.taken_pct

    @property
    def taken_amount(self):
        return self.used_amount + self.reserved_amount

    @property
    def reserved_pct(self):
        return max(0, self.taken_pct - self.used_pct)

    @property
    def state(self):
        if self.available <= 0:
            return "finished"
        if self.taken_pct >= 80:
            return "low"
        return "ok"

    STATE_LABELS = {"finished": gettext_lazy("Finished"), "low": gettext_lazy("Running low"), "ok": gettext_lazy("Available")}
    STATE_TONES = {"finished": "rose", "low": "amber", "ok": "green"}

    @property
    def state_label(self):
        return self.STATE_LABELS[self.state]

    @property
    def state_tone(self):
        return self.STATE_TONES[self.state]


class BudgetAdjustment(models.Model):
    """Funds added to (or taken from) a budget item, with the reason."""
    line = models.ForeignKey(BudgetLine, on_delete=models.CASCADE, related_name="adjustments")
    amount = models.DecimalField(max_digits=16, decimal_places=2, help_text=gettext_lazy("Positive adds funds, negative reduces."))
    reason = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.amount:+,.2f} on {self.line}"

    @property
    def is_addition(self):
        return self.amount >= 0


def suggested_period(company, today=None):
    """The budget period containing `today`, from the settings: (start, end, name)."""
    today = today or timezone.localdate()
    months = company.budget_months or 12
    first = company.budget_start_month or 1
    # Walk back from the start month of this year to the period that contains today.
    start = date(today.year, first, 1)
    while start > today:
        start = _add_months(start, -months)
    while _add_months(start, months) <= today:
        start = _add_months(start, months)
    end = _add_months(start, months) - timedelta(days=1)
    return start, end, period_name(start, end, months)


def next_period(company, after):
    """The period that follows one ending on `after`."""
    months = company.budget_months or 12
    start = after + timedelta(days=1)
    end = _add_months(start, months) - timedelta(days=1)
    return start, end, period_name(start, end, months)


def period_name(start, end, months):
    if months == 12:
        return f"FY {start.year}" if start.year == end.year else f"FY {start.year}/{end.year % 100:02d}"
    return f"{start:%b %Y} – {end:%b %Y}"


def _add_months(day, n):
    month = day.month - 1 + n
    return date(day.year + month // 12, month % 12 + 1, 1)
