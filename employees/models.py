from decimal import Decimal

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.core.validators import MinValueValidator
from django.db import models

from core.signatures import signature_path
from documents.storage import private_storage
from django.urls import reverse
from django.utils import timezone

from .phone import normalize_phone
from django.utils.translation import gettext_lazy
from django.utils.translation import gettext
from core.dates import local_date

class PayMethod(models.TextChoices):
    """How money reaches a person or institution."""
    BANK = "bank", gettext_lazy("Bank transfer")
    MOBILE = "mobile", gettext_lazy("Mobile money")


# Offered as suggestions in the forms; any other name can be typed.
BANKS = ["CRDB Bank", "NMB Bank", "NBC Bank", "Stanbic Bank", "Absa Bank", "Equity Bank", "Exim Bank",
         "DTB Bank", "KCB Bank", "Azania Bank", "TCB Bank", "Amana Bank", "Bank of Africa", "Standard Chartered"]
MOBILE_NETWORKS = ["M-Pesa", "Mixx by Yas (Tigo Pesa)", "Airtel Money", "HaloPesa", "T-Pesa"]


TONES = [
    ("indigo", gettext_lazy("Indigo")), ("blue", gettext_lazy("Blue")), ("teal", gettext_lazy("Teal")), ("green", gettext_lazy("Green")),
    ("amber", gettext_lazy("Amber")), ("orange", gettext_lazy("Orange")), ("rose", gettext_lazy("Rose")), ("violet", gettext_lazy("Violet")), ("slate", gettext_lazy("Slate")),
]


class ContractInfo:
    """Contract state: "none" (no due date), "upcoming", "active", "expiring" or "expired"."""

    TONES = {"none": "slate", "upcoming": "blue", "active": "green", "expiring": "amber", "expired": "rose"}

    def __init__(self, start, end, alert_days=30, today=None):
        today = today or timezone.localdate()
        self.start, self.end = start, end
        self.days_left = (end - today).days if end else None
        if not end:
            self.state, self.label = "none", gettext("No due date")
        elif self.days_left < 0:
            self.state, self.label = "expired", gettext("Expired {0} ago").format(_days(-self.days_left))
        elif self.days_left <= alert_days:
            self.state = "expiring"
            self.label = gettext("Ends today") if self.days_left == 0 else gettext("Ends in {0}").format(_days(self.days_left))
        elif start and start > today:
            self.state, self.label = "upcoming", gettext("Starts {0:%d %b %Y}").format(local_date(start))
        else:
            self.state, self.label = "active", gettext("{0} left").format(_days(self.days_left))
        self.tone = self.TONES[self.state]
        self.total_days = (end - start).days if start and end and end > start else None
        self.progress = None
        if self.total_days:
            elapsed = (today - start).days
            self.progress = max(0, min(100, round(100 * elapsed / self.total_days)))

    @property
    def days_overdue(self):
        return -self.days_left if self.days_left is not None and self.days_left < 0 else 0

    @property
    def duration(self):
        """"1 year 6 months", "3 months", "45 days"."""
        if not self.total_days:
            return ""
        months = round(self.total_days / 30.44)
        if months < 1:
            return _days(self.total_days)
        years, months = divmod(months, 12)
        parts = []
        if years:
            parts.append(gettext("{0} year{1}").format(years, 's' if years > 1 else ''))
        if months:
            parts.append(gettext("{0} month{1}").format(months, 's' if months > 1 else ''))
        return " ".join(parts)


def _days(n):
    return gettext("1 day") if n == 1 else gettext("{n} days").replace("{n}", str(n))


class Department(models.Model):
    name = models.CharField(max_length=120, unique=True)
    code = models.CharField(max_length=20, blank=True, help_text=gettext_lazy("Short code, e.g. HR or FIN."))
    description = models.TextField(blank=True)
    head = models.ForeignKey("Employee", on_delete=models.SET_NULL, null=True, blank=True,
                             related_name="departments_led", verbose_name=gettext_lazy("Head of department"))
    color = models.CharField(max_length=12, choices=TONES, default="indigo")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class EmployeeManager(BaseUserManager):
    use_in_migrations = True

    def _create(self, email, password, **fields):
        if not email:
            raise ValueError(gettext("An email address is required."))
        user = self.model(email=self.normalize_email(email).lower(), **fields)
        user.set_password(password) if password else user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **fields):
        fields.setdefault("is_superuser", False)
        return self._create(email, password, **fields)

    def create_superuser(self, email, password=None, **fields):
        fields["is_superuser"] = True
        return self._create(email, password, **fields)


class LeadershipRank(models.Model):
    """A step on the leadership ladder (Settings -> Leadership ranks).

    Payment requests climb the ladder one rank at a time, from lower to higher
    level. Employees without a rank hold the lowest one."""

    class Scope(models.TextChoices):
        DEPARTMENT = "department", gettext_lazy("Within their department")
        COMPANY = "company", gettext_lazy("Company-wide")

    name = models.CharField(max_length=80, unique=True)
    level = models.PositiveSmallIntegerField(
        unique=True, help_text=gettext_lazy("Higher is more senior. Requests go from a lower level to the next level up."))
    scope = models.CharField(
        gettext_lazy("Who can be tagged"), max_length=12, choices=Scope.choices, default=Scope.DEPARTMENT,
        help_text=gettext_lazy("Within their department: only holders in the sender's own department are offered. Company-wide: holders in any department (e.g. Directors)."))
    can_approve = models.BooleanField(
        gettext_lazy("Gives the final approval"), default=False,
        help_text=gettext_lazy("Holders (and anyone acting for them) approve payment requests and tag who pays."))
    for_department_heads = models.BooleanField(
        gettext_lazy("Department heads hold this rank"), default=False,
        help_text=gettext_lazy("The head set on a department counts as this rank for that department, whatever their own rank. Only one rank can have this."))
    color = models.CharField(max_length=12, choices=TONES, default="slate")
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["level"]
        verbose_name = gettext_lazy("leadership rank")

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.for_department_heads:
            LeadershipRank.objects.exclude(pk=self.pk).filter(for_department_heads=True).update(
                for_department_heads=False)


class Employee(AbstractBaseUser, PermissionsMixin):
    """An employee record, which is also the account the employee signs in with."""


    class Gender(models.TextChoices):
        MALE = "male", gettext_lazy("Male")
        FEMALE = "female", gettext_lazy("Female")
        OTHER = "other", gettext_lazy("Other")

    class EmploymentType(models.TextChoices):
        FULL_TIME = "full_time", gettext_lazy("Full-time")
        PART_TIME = "part_time", gettext_lazy("Part-time")
        CONTRACT = "contract", gettext_lazy("Contract")
        INTERN = "intern", gettext_lazy("Intern")

    employee_no = models.CharField(gettext_lazy("Employee ID"), max_length=20, unique=True, null=True, blank=True)
    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80)
    email = models.EmailField(unique=True)
    phone = models.CharField(gettext_lazy("Phone number"), max_length=20, unique=True, null=True, blank=True)
    language = models.CharField(gettext_lazy("Language"), max_length=8, blank=True,
                                choices=[("en", "English"), ("sw", "Kiswahili")],
                                help_text=gettext_lazy("The language the system is shown in for this person."))
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    photo = models.ImageField(upload_to="employees/", blank=True)
    signature = models.ImageField(upload_to=signature_path, storage=private_storage, blank=True, null=True)
    address = models.CharField(max_length=255, blank=True)

    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="employees")
    job_title = models.CharField(max_length=120, blank=True)
    rank = models.ForeignKey(
        LeadershipRank, on_delete=models.SET_NULL, null=True, blank=True, related_name="employees",
        verbose_name=gettext_lazy("Leadership rank"),
        help_text=gettext_lazy("Decides who can be tagged on a payment request: each rank sends to the next one up. Ranks are set in Settings -> Leadership ranks."))
    employment_type = models.CharField(max_length=12, choices=EmploymentType.choices,
                                       default=EmploymentType.FULL_TIME)
    manager = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="reports", verbose_name=gettext_lazy("Reports to"))
    date_joined = models.DateField(default=timezone.localdate)
    contract_start = models.DateField(gettext_lazy("Contract start date"), null=True, blank=True)
    contract_end = models.DateField(gettext_lazy("Contract due date"), null=True, blank=True,
                                    help_text=gettext_lazy("Leave empty for a permanent (open-ended) contract."))

    gross_salary = models.DecimalField(gettext_lazy("Gross salary (monthly)"), max_digits=14, decimal_places=2, null=True,
                                       blank=True, validators=[MinValueValidator(Decimal("0"))])
    deduct_nssf = models.BooleanField(gettext_lazy("NSSF"), default=True, help_text=gettext_lazy("Social security fund (employee share)."))
    deduct_paye = models.BooleanField(gettext_lazy("PAYE"), default=True, help_text=gettext_lazy("Income tax."))
    deduct_heslb = models.BooleanField(gettext_lazy("HESLB"), default=False, help_text=gettext_lazy("Student loan repayment."))
    deduct_nhif = models.BooleanField(gettext_lazy("NHIF"), default=True, help_text=gettext_lazy("Health insurance."))

    # Where the salary is paid. Bank is used when an account number is given, else mobile money;
    # the accountant can still change it for one payment before it goes for approval.
    bank_name = models.CharField(gettext_lazy("Bank"), max_length=80, blank=True)
    bank_branch = models.CharField(gettext_lazy("Branch"), max_length=80, blank=True)
    bank_account_name = models.CharField(gettext_lazy("Account name"), max_length=120, blank=True,
                                         help_text=gettext_lazy("As written on the account. Empty: the employee's name."))
    bank_account_number = models.CharField(gettext_lazy("Account number"), max_length=40, blank=True)
    mobile_money_network = models.CharField(gettext_lazy("Mobile money network"), max_length=40, blank=True)
    mobile_money_number = models.CharField(gettext_lazy("Mobile money number"), max_length=20, blank=True,
                                           help_text=gettext_lazy("Used when there is no bank account."))

    emergency_contact_name = models.CharField(max_length=120, blank=True)
    emergency_contact_phone = models.CharField(max_length=20, blank=True)
    notes = models.TextField(blank=True)

    # Inactive employees keep their record but cannot sign in.
    is_active = models.BooleanField(gettext_lazy("Active"), default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = EmployeeManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

    class Meta:
        ordering = ["first_name", "last_name"]
        permissions = [
            ("export_employee", "Can export employees to Excel"),
            ("manage_access", "Can assign roles and set passwords"),
            ("view_salary", "Can view salaries"),
            ("change_salary", "Can edit salaries and deductions"),
            ("manage_acting", "Can appoint acting leaders for anyone"),
            ("impersonate", "Can log in as another employee"),
        ]

    def __str__(self):
        return self.full_name

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        self.phone = normalize_phone(self.phone) or None
        super().save(*args, **kwargs)
        if not self.employee_no:
            self.employee_no = f"EMP-{self.pk:05d}"
            type(self).objects.filter(pk=self.pk).update(employee_no=self.employee_no)

    def get_absolute_url(self):
        return reverse("employee_detail", args=[self.pk])

    # Used by the Django admin site (/admin/): only superusers may open it.
    @property
    def is_staff(self):
        return self.is_superuser

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def rank_name(self):
        """Their leadership rank; without one they hold the lowest rank."""
        if self.rank_id:
            return self.rank.name
        lowest = LeadershipRank.objects.order_by("level").first()
        return lowest.name if lowest else "—"

    def get_full_name(self):
        return self.full_name

    def get_short_name(self):
        return self.first_name

    @property
    def initials(self):
        return ((self.first_name[:1] + self.last_name[:1]) or "?").upper()

    def contract_info(self, alert_days=30):
        """Where the contract stands today, for badges and progress bars."""
        return ContractInfo(self.contract_start, self.contract_end, alert_days)

    def salary_breakdown(self, company=None):
        """Gross, each deduction and take-home pay; None when no gross salary is set."""
        from .payroll import SalaryBreakdown
        return SalaryBreakdown.for_employee(self, company) if self.gross_salary is not None else None

    @property
    def status_label(self):
        return gettext("Active") if self.is_active else gettext("Inactive")

    def pay_accounts(self):
        """Each account on the profile, to choose from: {"bank": {...}, "mobile": {...}}, only those recorded."""
        found = {}
        if self.bank_account_number:
            found["bank"] = {"institution": self.bank_name, "account_name": self.bank_account_name or self.full_name,
                             "account_number": self.bank_account_number}
        if self.mobile_money_number:
            found["mobile"] = {"institution": self.mobile_money_network, "account_name": self.full_name,
                               "account_number": self.mobile_money_number}
        return found

    def pay_to(self):
        """Where this employee's salary goes by default: their bank account if they have one,
        else their mobile money number. A dict with method, institution, account_name and
        account_number (all empty when nothing is recorded)."""
        if self.bank_account_number:
            return {"method": PayMethod.BANK, "institution": self.bank_name,
                    "account_name": self.bank_account_name or self.full_name,
                    "account_number": self.bank_account_number, "branch": self.bank_branch}
        if self.mobile_money_number:
            return {"method": PayMethod.MOBILE, "institution": self.mobile_money_network,
                    "account_name": self.full_name, "account_number": self.mobile_money_number, "branch": ""}
        return {"method": "", "institution": "", "account_name": self.full_name, "account_number": "", "branch": ""}


class OtherDeduction(models.Model):
    """A deduction other than the statutory ones: a loan, union fee, SACCOS, advance and so on."""

    class Kind(models.TextChoices):
        PERCENT = "percent", gettext_lazy("% of gross")
        AMOUNT = "amount", gettext_lazy("Fixed amount")

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="other_deductions")
    name = models.CharField(max_length=80)
    kind = models.CharField(gettext_lazy("Type"), max_length=10, choices=Kind.choices, default=Kind.AMOUNT)
    value = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return self.name

    def amount_for(self, gross):
        if self.kind == self.Kind.PERCENT:
            return Decimal(gross) * self.value / 100
        return self.value


class ActingAssignment(models.Model):
    """An acting leader (Ag. / Kaimu): someone who stands in for a leader for a while.

    While it runs the leader is "away": they cannot be tagged, the acting person
    is offered in their place and may act on whatever waits on the leader's desk."""
    leader = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="acting_assignments")
    acting = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="acting_for",
                               verbose_name=gettext_lazy("Acting person"))
    start_date = models.DateField(gettext_lazy("From"), default=timezone.localdate)
    end_date = models.DateField(gettext_lazy("Until"))
    reason = models.CharField(max_length=200, blank=True, help_text=gettext_lazy("e.g. annual leave, official travel."))
    created_by = models.ForeignKey(Employee, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start_date", "-pk"]

    def __str__(self):
        return f"{self.acting} acting for {self.leader}"

    def state(self, today=None):
        today = today or timezone.localdate()
        if self.end_date < today:
            return "past"
        return "current" if self.start_date <= today else "upcoming"
