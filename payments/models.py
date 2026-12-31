"""
Payment requests (dokezo) and the minutes written on them as they move up.

A request is written by an employee and sent ("tagged") to one person. Whoever
holds it can forward it to the next person with a minute, give final approval
and send it to an accountant, or cancel it. Anyone who has taken part can cancel
it while it is open. The accountant then enters the payment details (method and
receiving account, never the amount) and completes it with a one-time SMS code:
the request is paid and an expense is recorded. When Snippe sends the money (see
payouts.py), the request waits in "sending" and is paid once Snippe confirms it.
"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy


class PaymentRequest(models.Model):
    class Status(models.TextChoices):
        IN_REVIEW = "in_review", gettext_lazy("Under review")
        APPROVED = "approved", gettext_lazy("Approved · with the accountant")
        READY = "ready", gettext_lazy("Prepared · awaiting final payment")
        SENDING = "sending", gettext_lazy("Sending the money")
        PAID = "paid", gettext_lazy("Paid")
        CANCELLED = "cancelled", gettext_lazy("Cancelled")

    class Category(models.TextChoices):
        SUPPLIES = "supplies", gettext_lazy("Office supplies")
        SERVICES = "services", gettext_lazy("Services")
        TRAVEL = "travel", gettext_lazy("Travel & allowances")
        UTILITIES = "utilities", gettext_lazy("Utilities")
        EQUIPMENT = "equipment", gettext_lazy("Equipment")
        MAINTENANCE = "maintenance", gettext_lazy("Repairs & maintenance")
        OTHER = "other", gettext_lazy("Other")

    class Method(models.TextChoices):
        BANK = "bank", gettext_lazy("Bank transfer")
        MOBILE = "mobile", gettext_lazy("Mobile money")
        CHEQUE = "cheque", gettext_lazy("Cheque")
        CASH = "cash", gettext_lazy("Cash")
        LIPA = "lipa", gettext_lazy("Lipa namba")

    class PayTo(models.TextChoices):
        EMPLOYEE = "employee", gettext_lazy("My own account")
        SUPPLIER = "supplier", gettext_lazy("A supplier or someone else")

    TONES = {"in_review": "amber", "approved": "blue", "ready": "violet", "sending": "teal", "paid": "green",
             "cancelled": "rose"}
    CATEGORY_TONES = {"supplies": "indigo", "services": "violet", "travel": "teal", "utilities": "amber",
                      "equipment": "blue", "maintenance": "orange", "other": "slate"}

    title = models.CharField(gettext_lazy("Subject"), max_length=160)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER)
    amount = models.DecimalField(max_digits=16, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    currency = models.CharField(max_length=8, default="TZS")
    payee = models.CharField(gettext_lazy("Pay to"), max_length=160, blank=True, help_text=gettext_lazy("Person or company to be paid."))
    payee_details = models.CharField(gettext_lazy("Payment details"), max_length=200, blank=True,
                                     help_text=gettext_lazy("Bank account, mobile money number or other details, if known."))
    # Who the requester wants paid (empty on older requests). A supplier's account is written on the
    # request, so every leader sees it; an employee's comes from their profile when it is paid.
    pay_to = models.CharField(gettext_lazy("Pay to"), max_length=10, choices=PayTo.choices, blank=True)
    payee_method = models.CharField(gettext_lazy("Account type"), max_length=10, choices=Method.choices, blank=True)
    payee_institution = models.CharField(gettext_lazy("Bank or network"), max_length=80, blank=True)
    payee_account = models.CharField(gettext_lazy("Account number"), max_length=40, blank=True)
    needed_by = models.DateField(gettext_lazy("Needed by"), null=True, blank=True)
    purpose = models.TextField(gettext_lazy("Purpose and justification"))
    budget_line = models.ForeignKey("budgets.BudgetLine", on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="requests", verbose_name=gettext_lazy("Budget item"),
                                    help_text=gettext_lazy("The planned budget this request is paid from."))

    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payment_requests")
    holder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="+", help_text=gettext_lazy("Whoever must act on it now."))
    participants = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.IN_REVIEW, db_index=True)

    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    paid_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="+")
    paid_on = models.DateField(null=True, blank=True)
    payment_method = models.CharField(max_length=10, choices=Method.choices, blank=True)
    payment_reference = models.CharField(max_length=80, blank=True)
    # Where the money goes, as entered by the accountant.
    pay_institution = models.CharField(gettext_lazy("Bank or network"), max_length=80, blank=True)
    pay_account_name = models.CharField(gettext_lazy("Account name"), max_length=170, blank=True)
    pay_account_number = models.CharField(gettext_lazy("Account or phone number"), max_length=40, blank=True)
    # The SMS code makes Snippe send the money, instead of recording a payment made by hand.
    via_snippe = models.BooleanField(gettext_lazy("Send the money with Snippe"), default=False)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+")
    prepared_at = models.DateTimeField(null=True, blank=True)
    # Ticked by the accountant when preparing: once paid, the requester must upload the receipt.
    receipt_required = models.BooleanField(gettext_lazy("Receipt required after payment"), default=False)
    receipt_uploaded_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]
        permissions = [
            ("view_all_requests", "Can see every payment request"),
            ("process_payment", "Can initiate payment of approved requests"),
        ]

    def __str__(self):
        return f"{self.number} · {self.title}"

    def get_absolute_url(self):
        return reverse("request_detail", args=[self.pk])

    @property
    def number(self):
        return f"DKZ-{self.created_at:%Y}-{self.pk:04d}" if self.pk and self.created_at else "DKZ-new"

    @property
    def tone(self):
        return self.TONES[self.status]

    @property
    def category_tone(self):
        return self.CATEGORY_TONES.get(self.category, "slate")

    @property
    def is_open(self):
        return self.status in (self.Status.IN_REVIEW, self.Status.APPROVED, self.Status.READY, self.Status.SENDING)

    @property
    def payee_line(self):
        """The supplier's account as requested: "Bank transfer · CRDB Bank · 0150 22"."""
        return " · ".join(str(x) for x in (self.get_payee_method_display(), self.payee_institution,
                                           self.payee_account) if x) if self.payee_account else ""

    @property
    def receipt_missing(self):
        """Paid, a receipt was asked for, and nobody has uploaded it yet."""
        return self.receipt_required and self.status == self.Status.PAID and self.receipt_uploaded_at is None


def attachment_path(instance, filename):
    return f"requests/{instance.request_id}/{filename}"


class RequestStep(models.Model):
    """One minute on a request: who did what, to whom, and what they wrote."""

    class Action(models.TextChoices):
        SUBMITTED = "submitted", gettext_lazy("Requested")
        FORWARDED = "forwarded", gettext_lazy("Forwarded")
        APPROVED = "approved", gettext_lazy("Approved")
        PREPARED = "prepared", gettext_lazy("Payment prepared")
        RETURNED = "returned", gettext_lazy("Returned to the accountant")
        SENT = "sent", gettext_lazy("Sent to Snippe")
        FAILED = "failed", gettext_lazy("Payment not completed")
        PAID = "paid", gettext_lazy("Paid")
        CANCELLED = "cancelled", gettext_lazy("Cancelled")
        RECEIPT = "receipt", gettext_lazy("Receipt uploaded")

    TONES = {"submitted": "indigo", "forwarded": "blue", "approved": "green", "prepared": "violet",
             "returned": "amber", "paid": "teal", "cancelled": "rose",
             "receipt": "green", "sent": "teal", "failed": "rose"}
    ICONS = {"submitted": "note", "forwarded": "send", "approved": "check", "prepared": "wallet",
             "returned": "arrow-left", "paid": "banknote", "cancelled": "x",
             "receipt": "receipt", "sent": "send", "failed": "alert"}

    request = models.ForeignKey(PaymentRequest, on_delete=models.CASCADE, related_name="steps")
    action = models.CharField(max_length=12, choices=Action.choices)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    to_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="+", verbose_name=gettext_lazy("Sent to"))
    # Set when the author acted as Ag. for the leader who held it, or when the
    # person tagged was the acting stand-in for a leader who was away.
    acting_for = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    to_acting_for = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                      blank=True, related_name="+")
    note = models.TextField(gettext_lazy("Minute"), blank=True)
    attachment = models.FileField(upload_to=attachment_path, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"{self.get_action_display()} · {self.request.number}"

    @property
    def tone(self):
        return self.TONES[self.action]

    @property
    def icon(self):
        return self.ICONS[self.action]

    @property
    def attachment_name(self):
        return self.attachment.name.rsplit("/", 1)[-1] if self.attachment else ""


class Payout(models.Model):
    """Money sent through Snippe for a request, or to one receiver of a payroll payment. A new one is made
    for each try, and none is ever deleted: it is how the system knows what Snippe was asked and never pays twice."""

    class Status(models.TextChoices):
        QUEUED = "queued", gettext_lazy("Waiting its turn")  # payrolls only: Snippe has not been asked yet
        UNKNOWN = "unknown", gettext_lazy("Waiting for Snippe's answer")
        PENDING = "pending", gettext_lazy("On its way")
        COMPLETED = "completed", gettext_lazy("Received")
        FAILED = "failed", gettext_lazy("Failed")
        REVERSED = "reversed", gettext_lazy("Sent back")

    OPEN = [Status.QUEUED, Status.UNKNOWN, Status.PENDING]
    TONES = {"queued": "slate", "unknown": "amber", "pending": "blue", "completed": "green", "failed": "rose", "reversed": "rose"}

    # One of the two:
    request = models.ForeignKey(PaymentRequest, on_delete=models.PROTECT, null=True, blank=True, related_name="payouts")
    line = models.ForeignKey("payroll.PaymentLine", on_delete=models.PROTECT, null=True, blank=True, related_name="payouts")
    key = models.CharField(max_length=30, unique=True)  # Idempotency-Key: the same key is never paid twice
    reference = models.CharField(max_length=80, blank=True, db_index=True)  # given by Snippe
    external_reference = models.CharField(max_length=80, blank=True)  # given by the bank or network
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.UNKNOWN, db_index=True)
    live = models.BooleanField(default=False)  # False: sandbox, no real money
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    fee = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    payload = models.JSONField(default=dict)  # exactly what was asked, to repeat it word for word
    problem = models.CharField(max_length=255, blank=True)
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)  # for a queued one: when Snippe was first asked
    checked_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [models.CheckConstraint(
            condition=models.Q(request__isnull=False, line__isnull=True) | models.Q(request__isnull=True, line__isnull=False),
            name="payout_for_a_request_or_a_payroll_line")]

    def __str__(self):
        return f"{self.key} · {self.get_status_display()}"

    @property
    def number(self):
        return self.request.number if self.request_id else f"{self.line.payment.number} {self.line.name}"

    @property
    def is_open(self):
        return self.status in self.OPEN

    @property
    def tone(self):
        return self.TONES[self.status]
