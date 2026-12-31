import calendar
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy
from django.utils.translation import gettext
from core.dates import month_name


def money_field(label=None):
    return models.DecimalField(label, max_digits=16, decimal_places=2, default=Decimal("0"))


def rate_field(label):
    return models.DecimalField(label, max_digits=5, decimal_places=2, default=Decimal("0"))


class Payroll(models.Model):
    """The salaries of one month. A month has at most one payroll that is not cancelled.

    A submitted payroll waits for approval. Approving it records its expenses
    and releases the payslips; cancelling it frees the month to be run again.
    Each payroll keeps a copy of the figures and rates it was made with, so that
    later changes to salaries or Company settings do not change it."""

    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("Pending approval")
        APPROVED = "approved", gettext_lazy("Approved")
        CANCELLED = "cancelled", gettext_lazy("Cancelled")

    TONES = {"pending": "amber", "approved": "green", "cancelled": "rose"}

    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(12)])
    pay_date = models.DateField()
    currency = models.CharField(max_length=8, default="TZS")

    nssf_rate = rate_field("NSSF rate (%)")
    nhif_rate = rate_field("NHIF rate (%)")
    heslb_rate = rate_field("HESLB rate (%)")
    employer_nssf_rate = rate_field("NSSF employer rate (%)")
    employer_nhif_rate = rate_field("NHIF employer rate (%)")
    sdl_rate = rate_field("SDL rate (%)")
    wcf_rate = rate_field("WCF rate (%)")

    employee_count = models.PositiveIntegerField(default=0)
    total_gross = money_field()
    total_deductions = money_field()
    total_net = money_field()
    total_employer = money_field(gettext_lazy("Employer contributions"))
    total_cost = money_field(gettext_lazy("Total cost to company"))

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+", verbose_name=gettext_lazy("Approved or cancelled by"))
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "-month"]
        constraints = [models.UniqueConstraint(fields=["year", "month"], condition=~models.Q(status="cancelled"),
                                               name="one_live_payroll_per_month")]
        permissions = [("approve_payroll", "Can approve or cancel payrolls"),
                       ("disburse_payroll", "Can give final approval to payroll payments")]

    def __str__(self):
        return f"Payroll {self.label}"

    def get_absolute_url(self):
        return reverse("payroll_detail", args=[self.pk])

    @property
    def period(self):
        return date(self.year, self.month, 1)

    @property
    def label(self):
        return f"{month_name(self.month)} {self.year}"

    @property
    def tone(self):
        return self.TONES[self.status]

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    @property
    def is_approved(self):
        return self.status == self.Status.APPROVED

    @property
    def is_cancelled(self):
        return self.status == self.Status.CANCELLED

    @staticmethod
    def last_day(year, month):
        return date(year, month, calendar.monthrange(year, month)[1])


class PayrollEntry(models.Model):
    """One employee's pay in a payroll: the figures printed on their payslip."""

    payroll = models.ForeignKey(Payroll, on_delete=models.CASCADE, related_name="entries")
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="payslips")
    # A copy of the employee's details at the time, kept if the employee is later changed or deleted.
    employee_no = models.CharField(max_length=20, blank=True)
    full_name = models.CharField(max_length=170)
    email = models.EmailField(blank=True)
    job_title = models.CharField(max_length=120, blank=True)
    department = models.CharField(max_length=120, blank=True)

    gross = money_field()
    taxable = money_field(gettext_lazy("Taxable income"))
    nssf = money_field("NSSF")
    paye = money_field("PAYE")
    heslb = money_field("HESLB")
    nhif = money_field("NHIF")
    other_total = money_field(gettext_lazy("Other deductions"))
    total_deductions = money_field()
    net = money_field("Take-home pay")
    other_deductions = models.JSONField(default=list, blank=True)  # [{"name", "basis", "amount"}]

    employer_nssf = money_field("NSSF (employer)")
    employer_nhif = money_field("NHIF (employer)")
    sdl = money_field("SDL")
    wcf = money_field("WCF")
    employer_total = money_field(gettext_lazy("Employer contributions"))

    class Meta:
        ordering = ["full_name"]
        verbose_name_plural = gettext_lazy("payroll entries")
        constraints = [models.UniqueConstraint(fields=["payroll", "employee"], name="one_entry_per_employee")]

    def __str__(self):
        return f"{self.full_name} · {self.payroll.label}"

    @property
    def cost(self):
        return self.gross + self.employer_total

    @property
    def initials(self):
        parts = self.full_name.split()
        return "".join(p[:1] for p in parts[:2]).upper() or "?"

    def deduction_lines(self):
        """(name, basis, amount) for every deduction on the payslip, in display order."""
        p = self.payroll
        lines = [
            ("NSSF", f"{_pct(p.nssf_rate)} of gross", self.nssf),
            ("PAYE", gettext("Income tax on gross less NSSF and NHIF"), self.paye),
            ("HESLB", f"{_pct(p.heslb_rate)} of gross", self.heslb),
            ("NHIF", f"{_pct(p.nhif_rate)} of gross", self.nhif),
        ]
        lines = [line for line in lines if line[2]]
        lines += [(o["name"], o.get("basis", ""), Decimal(o["amount"])) for o in self.other_deductions]
        return lines

    def employer_lines(self):
        p = self.payroll
        lines = [
            ("NSSF (employer)", f"{_pct(p.employer_nssf_rate)} of gross", self.employer_nssf),
            ("NHIF (employer)", f"{_pct(p.employer_nhif_rate)} of gross", self.employer_nhif),
            ("SDL", f"{_pct(p.sdl_rate)} of gross", self.sdl),
            ("WCF", f"{_pct(p.wcf_rate)} of gross", self.wcf),
        ]
        return [line for line in lines if line[2]]


def _pct(rate):
    return f"{Decimal(rate).normalize():f}%"


class PayrollAction(models.Model):
    """One step in a payroll's approval history."""

    class Kind(models.TextChoices):
        SUBMITTED = "submitted", gettext_lazy("Submitted")
        APPROVED = "approved", gettext_lazy("Approved")
        CANCELLED = "cancelled", gettext_lazy("Cancelled")

    TONES = {"submitted": "blue", "approved": "green", "cancelled": "rose"}
    ICONS = {"submitted": "upload", "approved": "check", "cancelled": "x"}

    payroll = models.ForeignKey(Payroll, on_delete=models.CASCADE, related_name="actions")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["-at", "-pk"]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.payroll.label}"

    @property
    def tone(self):
        return self.TONES[self.kind]

    @property
    def icon(self):
        return self.ICONS[self.kind]


class PayrollPayment(models.Model):
    """One transfer an approved payroll needs: the net salaries to the employees, or one
    deduction's total to whoever receives it (PAYE to TRA, both NSSF shares to NSSF, SACCOS...).

    The accountant confirms where the money goes and sends it for final approval; a
    director releases it with a one-time code."""

    class Status(models.TextChoices):
        WAITING = "waiting", gettext_lazy("Awaiting initiation")
        PENDING = "pending", gettext_lazy("Awaiting final approval")
        SENDING = "sending", gettext_lazy("Sending the money")  # released; Snippe is sending it
        PAID = "paid", gettext_lazy("Disbursed")

    TONES = {"waiting": "amber", "pending": "blue", "sending": "teal", "paid": "green"}

    payroll = models.ForeignKey(Payroll, on_delete=models.CASCADE, related_name="payments")
    key = models.CharField(max_length=80)  # "net", "paye", "nssf", ... or "other:<name>"
    position = models.PositiveSmallIntegerField(default=0)
    title = models.CharField(max_length=160)
    payee = models.CharField(gettext_lazy("Paid to"), max_length=120)
    category = models.CharField(max_length=20)  # an Expense.Category, for its colour
    amount = money_field()
    paid_amount = money_field()  # the lines paid so far; Snippe may reach some receivers and not others
    breakdown = models.JSONField(default=list, blank=True)  # [{"label", "amount"}]

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING, db_index=True)
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name="+")
    initiated_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["payroll", "position", "pk"]
        constraints = [models.UniqueConstraint(fields=["payroll", "key"], name="one_payment_per_payroll_key")]

    def __str__(self):
        return f"{self.title} · {self.payroll.label}"

    def get_absolute_url(self):
        return reverse("payroll_payment", args=[self.pk])

    @property
    def number(self):
        return f"PAY-{self.payroll.year}{self.payroll.month:02d}-{self.position + 1:02d}"

    @property
    def tone(self):
        return self.TONES[self.status]

    @property
    def due(self):
        """What is still to be paid."""
        return self.amount - self.paid_amount

    @property
    def category_tone(self):
        from finance.models import Expense
        return Expense(category=self.category).tone

    @property
    def is_net(self):
        return self.key == "net"

    @property
    def is_waiting(self):
        return self.status == self.Status.WAITING

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    @property
    def is_sending(self):
        return self.status == self.Status.SENDING

    @property
    def is_paid(self):
        return self.status == self.Status.PAID


class PaymentLine(models.Model):
    """One receiver of a payment and the account the money goes to. Net salaries have a
    line per employee (filled from their profile); other payments have one line."""

    class Method(models.TextChoices):  # the same values as employees.models.PayMethod
        BANK = "bank", gettext_lazy("Bank transfer")
        MOBILE = "mobile", gettext_lazy("Mobile money")

    class State(models.TextChoices):
        UNPAID = "unpaid", gettext_lazy("Not paid yet")
        SENDING = "sending", gettext_lazy("Sending the money")
        PAID = "paid", gettext_lazy("Paid")

    payment = models.ForeignKey(PayrollPayment, on_delete=models.CASCADE, related_name="lines")
    entry = models.ForeignKey(PayrollEntry, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    name = models.CharField(gettext_lazy("Receiver"), max_length=170)
    employee_no = models.CharField(max_length=20, blank=True)
    amount = money_field()
    method = models.CharField(max_length=10, choices=Method.choices, blank=True)
    institution = models.CharField(gettext_lazy("Bank or network"), max_length=80, blank=True)
    account_name = models.CharField(max_length=170, blank=True)
    account_number = models.CharField(gettext_lazy("Account or phone number"), max_length=40, blank=True)
    reference = models.CharField(gettext_lazy("Reference"), max_length=80, blank=True,
                                 help_text=gettext_lazy("Control number, payment reference or member number, if any."))
    via_snippe = models.BooleanField(default=False)  # else paid by hand once released
    state = models.CharField(max_length=10, choices=State.choices, default=State.UNPAID)
    edited = models.BooleanField(default=False, help_text=gettext_lazy("Changed by the accountant from the default."))

    class Meta:
        ordering = ["name", "pk"]

    def __str__(self):
        return f"{self.name} · {self.amount}"

    @property
    def is_complete(self):
        return bool(self.method and self.institution.strip() and self.account_number.strip())

    @property
    def payout(self):
        """The last try with Snippe, if any."""
        return next(iter(self.payouts.all()), None)


class PaymentAction(models.Model):
    """One step in a payroll payment's history."""

    class Kind(models.TextChoices):
        CREATED = "created", gettext_lazy("Ready for initiation")
        EDITED = "edited", gettext_lazy("Receiver accounts changed")
        INITIATED = "initiated", gettext_lazy("Sent for final approval")
        RETURNED = "returned", gettext_lazy("Cancelled · returned to the accountant")
        APPROVED = "approved", gettext_lazy("Approved & disbursed")
        SENT = "sent", gettext_lazy("Approved · sending with Snippe")
        ARRIVED = "arrived", gettext_lazy("All the money arrived")
        FAILED = "failed", gettext_lazy("Some money did not arrive")

    TONES = {"created": "slate", "edited": "amber", "initiated": "blue", "returned": "rose", "approved": "green",
             "sent": "blue", "arrived": "green", "failed": "rose"}
    ICONS = {"created": "receipt", "edited": "edit", "initiated": "send", "returned": "x", "approved": "check",
             "sent": "send", "arrived": "check", "failed": "alert"}

    payment = models.ForeignKey(PayrollPayment, on_delete=models.CASCADE, related_name="actions")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["-at", "-pk"]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.payment}"

    @property
    def tone(self):
        return self.TONES[self.kind]

    @property
    def icon(self):
        return self.ICONS[self.kind]
