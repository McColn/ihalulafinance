"""
The asset register: what the company owns, who holds it, where it is, what it is worth.

* AssetCategory – groups assets (IT equipment, vehicles…) and gives their tag prefix
                  and default useful life.
* Asset         – one item, with its tag, purchase, value (and depreciation), warranty,
                  insurance and current holder.
* Maintenance   – services and repairs, with their cost and the next one due.
* AssetEvent    – the history: added, assigned, returned, status changes, disposal…
"""
import math
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

from employees.models import TONES, Department
from django.utils.translation import gettext_lazy

ZERO = Decimal("0")
CENT = Decimal("0.01")


class AssetCategory(models.Model):
    name = models.CharField(max_length=80, unique=True)
    code = models.CharField(gettext_lazy("Tag prefix"), max_length=6, unique=True,
                            help_text=gettext_lazy("Starts each asset tag in this category, e.g. IT → IT-0001."))
    color = models.CharField(max_length=12, choices=TONES, default="indigo")
    useful_life_years = models.PositiveSmallIntegerField(
        gettext_lazy("Default useful life (years)"), null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text=gettext_lazy("Suggested for straight-line depreciation of new assets. Leave empty if they do not depreciate."))
    description = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = gettext_lazy("asset categories")

    def __str__(self):
        return self.name


def photo_path(instance, filename):
    return f"assets/photos/{timezone.now():%Y/%m}/{filename}"


def document_path(instance, filename):
    return f"assets/files/{timezone.now():%Y/%m}/{filename}"


class Asset(models.Model):
    class Status(models.TextChoices):
        IN_USE = "in_use", gettext_lazy("In use")
        IN_STORE = "in_store", gettext_lazy("In store · available")
        REPAIR = "repair", gettext_lazy("Under repair")
        LOST = "lost", gettext_lazy("Lost or stolen")
        RETIRED = "retired", gettext_lazy("Retired")
        DISPOSED = "disposed", gettext_lazy("Disposed")

    class Condition(models.TextChoices):
        NEW = "new", gettext_lazy("New")
        GOOD = "good", gettext_lazy("Good")
        FAIR = "fair", gettext_lazy("Fair")
        POOR = "poor", gettext_lazy("Poor")
        BROKEN = "broken", gettext_lazy("Broken")

    class Depreciation(models.TextChoices):
        NONE = "none", gettext_lazy("No depreciation")
        STRAIGHT = "straight", gettext_lazy("Straight line")
        REDUCING = "reducing", gettext_lazy("Reducing balance")

    class Disposal(models.TextChoices):
        SOLD = "sold", gettext_lazy("Sold")
        SCRAPPED = "scrapped", gettext_lazy("Scrapped")
        DONATED = "donated", gettext_lazy("Donated")
        WRITTEN_OFF = "written_off", gettext_lazy("Written off (lost or stolen)")
        RETURNED = "returned", gettext_lazy("Returned to the supplier")

    STATUS_TONES = {"in_use": "green", "in_store": "blue", "repair": "amber", "lost": "rose", "retired": "slate",
                    "disposed": "slate"}
    CONDITION_TONES = {"new": "teal", "good": "green", "fair": "amber", "poor": "orange", "broken": "rose"}

    # Identity
    tag = models.CharField(gettext_lazy("Asset tag"), max_length=30, unique=True,
                           help_text=gettext_lazy("Leave empty to number it automatically, e.g. IT-0007."))
    name = models.CharField(max_length=160)
    category = models.ForeignKey(AssetCategory, on_delete=models.PROTECT, related_name="assets")
    brand = models.CharField(gettext_lazy("Brand / make"), max_length=80, blank=True)
    model_name = models.CharField(gettext_lazy("Model"), max_length=80, blank=True)
    serial_number = models.CharField(gettext_lazy("Serial number"), max_length=80, blank=True)
    description = models.TextField(blank=True)
    photo = models.ImageField(upload_to=photo_path, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.IN_STORE, db_index=True)
    condition = models.CharField(max_length=8, choices=Condition.choices, default=Condition.GOOD)

    # Where it is and who has it
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    location = models.CharField(max_length=120, blank=True, help_text=gettext_lazy("Office, room, branch or site."))
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="assets", verbose_name=gettext_lazy("Assigned to"))
    assigned_on = models.DateField(null=True, blank=True)

    # Purchase and value (all optional)
    purchase_date = models.DateField(null=True, blank=True)
    supplier = models.CharField(max_length=120, blank=True)
    invoice_number = models.CharField(gettext_lazy("Invoice / receipt no."), max_length=60, blank=True)
    purchase_cost = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True,
                                        validators=[MinValueValidator(ZERO)])
    depreciation = models.CharField(gettext_lazy("Depreciation method"), max_length=10, choices=Depreciation.choices,
                                    default=Depreciation.NONE)
    useful_life_years = models.PositiveSmallIntegerField(gettext_lazy("Useful life (years)"), null=True, blank=True,
                                                         validators=[MinValueValidator(1), MaxValueValidator(100)])
    depreciation_rate = models.DecimalField(gettext_lazy("Rate per year (%)"), max_digits=5, decimal_places=2, null=True,
                                            blank=True, validators=[MinValueValidator(Decimal("0.01")),
                                                                    MaxValueValidator(Decimal("100"))])
    salvage_value = models.DecimalField(gettext_lazy("Residual value"), max_digits=16, decimal_places=2, null=True, blank=True,
                                        validators=[MinValueValidator(ZERO)],
                                        help_text=gettext_lazy("What it is expected to be worth at the end of its life."))
    current_value = models.DecimalField(gettext_lazy("Current value (valuation)"), max_digits=16, decimal_places=2, null=True,
                                        blank=True, validators=[MinValueValidator(ZERO)],
                                        help_text=gettext_lazy("Optional: a valuation that replaces the calculated value."))
    valued_on = models.DateField(gettext_lazy("Valuation date"), null=True, blank=True)

    # Cover
    warranty_expires = models.DateField(gettext_lazy("Warranty until"), null=True, blank=True)
    insurer = models.CharField(max_length=120, blank=True)
    insurance_policy = models.CharField(gettext_lazy("Policy number"), max_length=60, blank=True)
    insurance_expires = models.DateField(gettext_lazy("Insured until"), null=True, blank=True)
    next_service = models.DateField(gettext_lazy("Next service due"), null=True, blank=True)

    notes = models.TextField(blank=True)
    attachment = models.FileField(gettext_lazy("Invoice or document"), upload_to=document_path, blank=True)

    # Disposal
    disposed_on = models.DateField(null=True, blank=True)
    disposal_method = models.CharField(max_length=12, choices=Disposal.choices, blank=True)
    disposal_amount = models.DecimalField(gettext_lazy("Amount received"), max_digits=16, decimal_places=2, null=True, blank=True)
    disposal_note = models.TextField(blank=True)

    # Links to the cash flow, when recorded there
    purchase_expense = models.ForeignKey("finance.Expense", on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name="+")
    disposal_income = models.ForeignKey("finance.Income", on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name="+")

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tag"]
        permissions = [
            ("manage_asset_categories", "Manage asset categories"),
        ]

    def __str__(self):
        return f"{self.tag} · {self.name}"

    def get_absolute_url(self):
        return reverse("asset_detail", args=[self.pk])

    # ------------------------------------------------------------------ display
    @property
    def status_tone(self):
        return self.STATUS_TONES.get(self.status, "slate")

    @property
    def condition_tone(self):
        return self.CONDITION_TONES.get(self.condition, "slate")

    @property
    def make_model(self):
        return " ".join(x for x in (self.brand, self.model_name) if x)

    @property
    def is_active(self):
        return self.status != self.Status.DISPOSED

    @property
    def attachment_name(self):
        return self.attachment.name.rsplit("/", 1)[-1] if self.attachment else ""

    # ------------------------------------------------------------------ dates that need attention
    @staticmethod
    def _days_left(day):
        return (day - timezone.localdate()).days if day else None

    @property
    def warranty_days(self):
        return self._days_left(self.warranty_expires)

    @property
    def insurance_days(self):
        return self._days_left(self.insurance_expires)

    @property
    def service_days(self):
        return self._days_left(self.next_service)

    # ------------------------------------------------------------------ value
    def _years_owned(self, on=None):
        if not self.purchase_date:
            return 0.0
        on = on or timezone.localdate()
        return max(0.0, (on - self.purchase_date).days / 365.25)

    def _floor(self):
        return self.salvage_value or ZERO

    def depreciates(self):
        if self.purchase_cost is None or not self.purchase_date:
            return False
        if self.depreciation == self.Depreciation.STRAIGHT:
            return bool(self.useful_life_years)
        if self.depreciation == self.Depreciation.REDUCING:
            return bool(self.depreciation_rate)
        return False

    def calculated_value(self, on=None):
        """Book value from the purchase cost and the depreciation method (None without a cost)."""
        if self.purchase_cost is None:
            return None
        cost = self.purchase_cost
        if not self.depreciates():
            return cost
        floor = min(self._floor(), cost)
        years = self._years_owned(on)
        if self.depreciation == self.Depreciation.STRAIGHT:
            yearly = (cost - floor) / self.useful_life_years
            value = cost - yearly * Decimal(str(years))
        else:
            rate = float(self.depreciation_rate) / 100
            value = cost * Decimal(str(math.pow(1 - rate, years))) if rate < 1 else floor
        return max(floor, value).quantize(CENT, ROUND_HALF_UP)

    @property
    def book_value(self):
        """What it is worth now: the valuation if one was entered, else the calculated value."""
        if self.status == self.Status.DISPOSED:
            return ZERO
        if self.current_value is not None:
            return self.current_value
        return self.calculated_value()

    @property
    def value_source(self):
        if self.status == self.Status.DISPOSED:
            return "disposed"
        if self.current_value is not None:
            return "valuation"
        if self.purchase_cost is None:
            return ""
        return "depreciated" if self.depreciates() else "cost"

    @property
    def accumulated_depreciation(self):
        value = self.calculated_value()
        if value is None or not self.depreciates():
            return None
        return self.purchase_cost - value

    def schedule(self, limit=15):
        """Year by year: [(year no., from, to, opening, depreciation, closing)]."""
        if not self.depreciates():
            return []
        rows, opening = [], self.purchase_cost
        start = self.purchase_date
        for n in range(1, limit + 1):
            try:
                end = start.replace(year=start.year + 1)
            except ValueError:  # 29 February
                end = start.replace(year=start.year + 1, day=28)
            closing = self.calculated_value(end)
            rows.append({"n": n, "start": start, "end": end, "opening": opening, "amount": opening - closing,
                         "closing": closing, "current": start <= timezone.localdate() < end})
            if closing <= min(self._floor(), self.purchase_cost):
                break
            opening, start = closing, end
        return rows


class Maintenance(models.Model):
    class Kind(models.TextChoices):
        SERVICE = "service", gettext_lazy("Routine service")
        REPAIR = "repair", gettext_lazy("Repair")
        INSPECTION = "inspection", gettext_lazy("Inspection")
        UPGRADE = "upgrade", gettext_lazy("Upgrade")
        OTHER = "other", gettext_lazy("Other")

    KIND_TONES = {"service": "blue", "repair": "amber", "inspection": "teal", "upgrade": "violet", "other": "slate"}

    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="maintenance")
    date = models.DateField()
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.SERVICE)
    description = models.CharField(max_length=200)
    vendor = models.CharField(gettext_lazy("Done by"), max_length=120, blank=True, help_text=gettext_lazy("Technician, garage or company."))
    cost = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True,
                               validators=[MinValueValidator(ZERO)])
    next_due = models.DateField(gettext_lazy("Next service due"), null=True, blank=True)
    attachment = models.FileField(gettext_lazy("Invoice or report"), upload_to=document_path, blank=True)
    expense = models.ForeignKey("finance.Expense", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-pk"]
        verbose_name_plural = gettext_lazy("maintenance records")

    def __str__(self):
        return f"{self.get_kind_display()} · {self.asset.tag}"

    @property
    def tone(self):
        return self.KIND_TONES.get(self.kind, "slate")

    @property
    def attachment_name(self):
        return self.attachment.name.rsplit("/", 1)[-1] if self.attachment else ""


class AssetEvent(models.Model):
    class Kind(models.TextChoices):
        CREATED = "created", gettext_lazy("Added to the register")
        EDITED = "edited", gettext_lazy("Details changed")
        ASSIGNED = "assigned", gettext_lazy("Assigned")
        RETURNED = "returned", gettext_lazy("Returned")
        STATUS = "status", gettext_lazy("Status changed")
        MAINTENANCE = "maintenance", gettext_lazy("Maintenance")
        DISPOSED = "disposed", gettext_lazy("Disposed")
        RESTORED = "restored", gettext_lazy("Back in the register")

    TONES = {"created": "indigo", "edited": "slate", "assigned": "green", "returned": "blue", "status": "amber",
             "maintenance": "teal", "disposed": "rose", "restored": "violet"}
    ICONS = {"created": "plus", "edited": "edit", "assigned": "user", "returned": "arrow-left", "status": "sliders",
             "maintenance": "tool", "disposed": "trash", "restored": "check"}

    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="+", help_text=gettext_lazy("Who received or gave back the asset."))
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.asset.tag}"

    @property
    def tone(self):
        return self.TONES.get(self.kind, "slate")

    @property
    def icon(self):
        return self.ICONS.get(self.kind, "note")

