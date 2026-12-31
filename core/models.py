from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy

from documents.storage import private_storage

from .signatures import stamp_path


class CompanySettings(models.Model):
    """The company's own details. There is only ever one row (pk=1)."""

    name = models.CharField(gettext_lazy("Company name"), max_length=120)
    motto = models.CharField(max_length=200, blank=True, help_text=gettext_lazy("Shown under the name in the sidebar and on the sign-in page."))
    logo = models.ImageField(upload_to="company/", blank=True)
    stamp = models.ImageField(gettext_lazy("Company stamp"), upload_to=stamp_path, storage=private_storage, blank=True, null=True)
    email = models.EmailField(gettext_lazy("Company email"), blank=True)
    phone = models.CharField(gettext_lazy("Company phone"), max_length=30, blank=True)
    website = models.URLField(blank=True)
    address = models.CharField(max_length=255, blank=True)
    contract_alert_days = models.PositiveSmallIntegerField(
        gettext_lazy("Warn about contracts ending within (days)"), default=30,
        help_text=gettext_lazy("Contracts ending within this many days are marked “expiring soon”."))
    currency = models.CharField(max_length=8, default="TZS", help_text=gettext_lazy("Shown next to salaries, e.g. TZS."))
    nssf_rate = models.DecimalField(gettext_lazy("NSSF rate (%)"), max_digits=5, decimal_places=2, default=Decimal("10"),
                                    help_text=gettext_lazy("Employee's share of the pension contribution, as a % of gross."))
    nhif_rate = models.DecimalField(gettext_lazy("NHIF rate (%)"), max_digits=5, decimal_places=2, default=Decimal("3"),
                                    help_text=gettext_lazy("Employee's share of health insurance, as a % of gross."))
    heslb_rate = models.DecimalField(gettext_lazy("HESLB rate (%)"), max_digits=5, decimal_places=2, default=Decimal("15"),
                                     help_text=gettext_lazy("Student loan repayment, as a % of gross."))
    # What the company pays on top of gross salary. A rate of 0 turns the cost off.
    employer_nssf_rate = models.DecimalField(
        gettext_lazy("NSSF employer rate (%)"), max_digits=5, decimal_places=2, default=Decimal("10"),
        help_text=gettext_lazy("Company's share of the pension contribution, for employees who pay NSSF."))
    employer_nhif_rate = models.DecimalField(
        gettext_lazy("NHIF employer rate (%)"), max_digits=5, decimal_places=2, default=Decimal("3"),
        help_text=gettext_lazy("Company's share of health insurance, for employees who pay NHIF."))
    sdl_rate = models.DecimalField(
        gettext_lazy("SDL rate (%)"), max_digits=5, decimal_places=2, default=Decimal("3.5"),
        help_text=gettext_lazy("Skills Development Levy on gross pay, paid to TRA. Set 0 if the company is exempt."))
    wcf_rate = models.DecimalField(
        gettext_lazy("WCF rate (%)"), max_digits=5, decimal_places=2, default=Decimal("0.5"),
        help_text=gettext_lazy("Workers Compensation Fund contribution on gross pay."))
    # The budget year: when it starts and how long each budget period runs.
    budget_start_month = models.PositiveSmallIntegerField(
        gettext_lazy("Budget period starts in"), default=1, choices=[(i, m) for i, m in enumerate(
            [gettext_lazy("January"), gettext_lazy("February"), gettext_lazy("March"), gettext_lazy("April"), gettext_lazy("May"), gettext_lazy("June"), gettext_lazy("July"), gettext_lazy("August"), gettext_lazy("September"), gettext_lazy("October"),
             gettext_lazy("November"), gettext_lazy("December")], start=1)],
        help_text=gettext_lazy("First month of the budget year, e.g. July for a July–June financial year."))
    budget_months = models.PositiveSmallIntegerField(
        gettext_lazy("Each budget period lasts"), default=12, choices=[(12, gettext_lazy("12 months (yearly)")), (6, gettext_lazy("6 months")),
                                                         (3, gettext_lazy("3 months (quarterly)"))],
        help_text=gettext_lazy("New budget periods are suggested with these dates; you can still adjust them."))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("company settings")
        verbose_name_plural = gettext_lazy("company settings")

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj = cls.objects.filter(pk=1).first()
        if obj is None:
            obj = cls(pk=1, name=settings.COMPANY_NAME)
            obj.save()
        return obj

    @property
    def initial(self):
        return (self.name[:1] or "C").upper()


class Notification(models.Model):
    """A message for one person inside the system: "Asha sent you DKZ-0012 for review"."""

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name="+")
    text = models.CharField(max_length=255)
    url = models.CharField(max_length=255, blank=True)
    icon = models.CharField(max_length=20, default="bell")
    tone = models.CharField(max_length=12, default="indigo")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["recipient", "read_at"])]

    def __str__(self):
        return self.text

    @property
    def is_unread(self):
        return self.read_at is None


class ApprovalToken(models.Model):
    """A one-time code sent by SMS to confirm a sensitive action (see core.tokens)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    purpose = models.CharField(max_length=40)
    subject = models.CharField(max_length=128, help_text=gettext_lazy("Fingerprint of exactly what is being approved."))
    code_hash = models.CharField(max_length=128, blank=True)
    sent_to = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.purpose} code for {self.user}"

    @property
    def is_live(self):
        from django.utils import timezone
        return self.used_at is None and self.expires_at > timezone.now()
