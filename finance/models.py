from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy


class Expense(models.Model):
    """Money the company spends. A payroll records one expense per kind of cost
    (net salaries, PAYE, each NSSF share, SDL, ...), so that a balance statement
    can show each of them on its own line."""

    class Category(models.TextChoices):
        SALARIES = "salaries", gettext_lazy("Net salaries")
        PAYE = "paye", gettext_lazy("PAYE")
        NSSF = "nssf", gettext_lazy("NSSF")
        NHIF = "nhif", gettext_lazy("NHIF")
        HESLB = "heslb", gettext_lazy("HESLB")
        SDL = "sdl", gettext_lazy("SDL")
        WCF = "wcf", gettext_lazy("WCF")
        DEDUCTION = "deduction", gettext_lazy("Other deduction")
        SUPPLIES = "supplies", gettext_lazy("Office supplies")
        SERVICES = "services", gettext_lazy("Services")
        TRAVEL = "travel", gettext_lazy("Travel & allowances")
        UTILITIES = "utilities", gettext_lazy("Utilities")
        EQUIPMENT = "equipment", gettext_lazy("Equipment")
        MAINTENANCE = "maintenance", gettext_lazy("Repairs & maintenance")
        OTHER = "other", gettext_lazy("Other")

    class Source(models.TextChoices):
        NET_PAY = "net_pay", gettext_lazy("Net pay to employees")
        EMPLOYEE = "employee", gettext_lazy("Deducted from employees")
        EMPLOYER = "employer", gettext_lazy("Paid by the company")
        REQUEST = "request", gettext_lazy("Payment request")
        GENERAL = "general", gettext_lazy("General expense")

    date = models.DateField()
    category = models.CharField(max_length=20, choices=Category.choices)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.GENERAL)
    title = models.CharField(max_length=160)
    payee = models.CharField(gettext_lazy("Paid to"), max_length=120, blank=True)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    payroll = models.ForeignKey("payroll.Payroll", on_delete=models.CASCADE, null=True, blank=True,
                                related_name="expenses")
    payment_request = models.ForeignKey("payments.PaymentRequest", on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name="expenses")
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "pk"]

    def __str__(self):
        return f"{self.title} ({self.date:%b %Y})"

    @property
    def tone(self):
        return {
            "salaries": "green", "paye": "rose", "nssf": "indigo", "nhif": "teal", "heslb": "amber",
            "sdl": "orange", "wcf": "violet", "deduction": "blue", "supplies": "indigo", "services": "violet",
            "travel": "teal", "utilities": "amber", "equipment": "blue", "maintenance": "orange",
        }.get(self.category, "slate")


def income_attachment_path(instance, filename):
    from django.utils import timezone
    return f"finance/income/{timezone.now():%Y/%m}/{filename}"


class Income(models.Model):
    """Money that comes into the company: sales, fees, grants, loans... It sits next to
    the expenses on the cash flow page."""

    class Category(models.TextChoices):
        SALES = "sales", gettext_lazy("Sales")
        FEES = "fees", gettext_lazy("Service fees")
        CONTRACT = "contract", gettext_lazy("Contract / project payment")
        GRANT = "grant", gettext_lazy("Grant or donation")
        LOAN = "loan", gettext_lazy("Loan received")
        CAPITAL = "capital", gettext_lazy("Capital from owners")
        REFUND = "refund", gettext_lazy("Refund received")
        INTEREST = "interest", gettext_lazy("Bank interest")
        ASSET_SALE = "asset_sale", gettext_lazy("Sale of assets")
        OTHER_INCOME = "other_income", gettext_lazy("Other income")

    class Method(models.TextChoices):
        BANK = "bank", gettext_lazy("Bank transfer")
        MOBILE = "mobile", gettext_lazy("Mobile money")
        CASH = "cash", gettext_lazy("Cash")
        CHEQUE = "cheque", gettext_lazy("Cheque")

    date = models.DateField(gettext_lazy("Date received"))
    category = models.CharField(max_length=20, choices=Category.choices)
    title = models.CharField(gettext_lazy("Description"), max_length=160)
    received_from = models.CharField(gettext_lazy("Received from"), max_length=120)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    method = models.CharField(gettext_lazy("Received by"), max_length=10, choices=Method.choices, default=Method.BANK)
    account = models.CharField(gettext_lazy("Received into"), max_length=120, blank=True,
                               help_text=gettext_lazy("The company account, e.g. CRDB 0150 123 456 or M-Pesa till."))
    reference = models.CharField(gettext_lazy("Reference / receipt no."), max_length=80, blank=True)
    notes = models.TextField(blank=True)
    attachment = models.FileField(gettext_lazy("Receipt or proof"), upload_to=income_attachment_path, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-pk"]
        verbose_name = gettext_lazy("money in record")
        verbose_name_plural = gettext_lazy("money in records")

    def __str__(self):
        return f"{self.title} ({self.date:%d %b %Y})"

    @property
    def tone(self):
        return {
            "sales": "green", "fees": "teal", "contract": "blue", "grant": "violet", "loan": "amber",
            "capital": "indigo", "refund": "orange", "interest": "rose", "asset_sale": "teal",
        }.get(self.category, "slate")

    @property
    def attachment_name(self):
        return self.attachment.name.rsplit("/", 1)[-1] if self.attachment else ""


class Collection(models.Model):
    """Money asked from a customer's phone through Snippe (see collect.py). Once they pay, it becomes
    a money in record; what they did not pay stays here only."""

    class Status(models.TextChoices):
        UNKNOWN = "unknown", gettext_lazy("Waiting for Snippe's answer")
        PENDING = "pending", gettext_lazy("Waiting for the customer")
        COMPLETED = "completed", gettext_lazy("Paid")
        FAILED = "failed", gettext_lazy("Not paid")
        CANCELLED = "cancelled", gettext_lazy("Cancelled or expired")
        REVERSED = "reversed", gettext_lazy("Taken back")

    OPEN = [Status.UNKNOWN, Status.PENDING]
    TONES = {"unknown": "amber", "pending": "blue", "completed": "green", "failed": "rose", "cancelled": "slate",
             "reversed": "rose"}

    title = models.CharField(gettext_lazy("Description"), max_length=140)
    category = models.CharField(gettext_lazy("Category"), max_length=20, choices=Income.Category.choices, default=Income.Category.SALES)
    customer = models.CharField(gettext_lazy("Customer's name"), max_length=120)
    phone = models.CharField(gettext_lazy("Customer's mobile number"), max_length=20)
    email = models.EmailField(gettext_lazy("Customer's email"), blank=True)
    amount = models.DecimalField(gettext_lazy("Amount"), max_digits=16, decimal_places=2)
    fee = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    key = models.CharField(max_length=30, unique=True)  # Idempotency-Key
    reference = models.CharField(max_length=80, blank=True, db_index=True)  # given by Snippe
    external_reference = models.CharField(max_length=80, blank=True)  # given by the network
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.UNKNOWN, db_index=True)
    live = models.BooleanField(default=False)  # False: sandbox, no real money
    problem = models.CharField(max_length=255, blank=True)
    income = models.OneToOneField(Income, on_delete=models.SET_NULL, null=True, blank=True, related_name="collection")
    fee_expense = models.OneToOneField(Expense, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
        default_permissions = ()  # those who may record money in may collect it

    def __str__(self):
        return f"{self.customer} · {self.title}"

    @property
    def is_open(self):
        return self.status in self.OPEN

    @property
    def tone(self):
        return self.TONES[self.status]
