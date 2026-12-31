"""
The books: a chart of accounts and the journal entries the accountant writes by hand.

Everything else in the system (money in, expenses, payroll payments, payment requests,
assets bought, depreciated and disposed of) is turned into balanced double-entry
postings by ledger.py when a report is asked for, so the reports always agree with the
records they come from. Journal entries add what the system cannot know: opening
balances, loans repaid, money owed, corrections.
"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy

ZERO = Decimal("0.00")


class Account(models.Model):
    class Type(models.TextChoices):
        ASSET = "asset", gettext_lazy("Asset")
        LIABILITY = "liability", gettext_lazy("Liability")
        EQUITY = "equity", gettext_lazy("Equity")
        INCOME = "income", gettext_lazy("Income")
        EXPENSE = "expense", gettext_lazy("Expense")

    class Section(models.TextChoices):
        CURRENT_ASSET = "current_asset", gettext_lazy("Current assets")
        NON_CURRENT_ASSET = "non_current_asset", gettext_lazy("Non-current assets")
        CURRENT_LIABILITY = "current_liability", gettext_lazy("Current liabilities")
        NON_CURRENT_LIABILITY = "non_current_liability", gettext_lazy("Non-current liabilities")
        EQUITY = "equity", gettext_lazy("Equity")
        OPERATING_INCOME = "operating_income", gettext_lazy("Revenue")
        OTHER_INCOME = "other_income", gettext_lazy("Other income")
        PAYROLL = "payroll", gettext_lazy("Staff costs")
        OPERATING_EXPENSE = "operating_expense", gettext_lazy("Operating expenses")
        DEPRECIATION = "depreciation", gettext_lazy("Depreciation")
        OTHER_EXPENSE = "other_expense", gettext_lazy("Other expenses")

    SECTIONS_OF = {
        "asset": ["current_asset", "non_current_asset"],
        "liability": ["current_liability", "non_current_liability"],
        "equity": ["equity"],
        "income": ["operating_income", "other_income"],
        "expense": ["payroll", "operating_expense", "depreciation", "other_expense"],
    }
    TONES = {"asset": "blue", "liability": "amber", "equity": "violet", "income": "green", "expense": "rose"}

    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=120)
    type = models.CharField(max_length=10, choices=Type.choices)
    section = models.CharField(max_length=24, choices=Section.choices)
    key = models.CharField(max_length=30, unique=True, null=True, blank=True, editable=False,
                           help_text=gettext_lazy("Set on the accounts the system posts to by itself."))
    description = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(gettext_lazy("In use"), default=True)

    class Meta:
        ordering = ["code"]
        permissions = [
            ("view_financial_reports", "View the financial statements (balance sheet, trial balance, ledger)"),
            ("manage_books", "Write journal entries, opening balances and the chart of accounts"),
            ("view_company_report", "View the company report"),
        ]

    def __str__(self):
        return f"{self.code} · {self.name}"

    def get_absolute_url(self):
        return reverse("account_ledger", args=[self.pk])

    @property
    def debit_normal(self):
        return self.type in (self.Type.ASSET, self.Type.EXPENSE)

    @property
    def is_balance_sheet(self):
        return self.type in (self.Type.ASSET, self.Type.LIABILITY, self.Type.EQUITY)

    @property
    def tone(self):
        return self.TONES.get(self.type, "slate")

    @property
    def is_system(self):
        return bool(self.key)


class JournalEntry(models.Model):
    class Kind(models.TextChoices):
        GENERAL = "general", gettext_lazy("Journal entry")
        OPENING = "opening", gettext_lazy("Opening balances")
        ADJUSTMENT = "adjustment", gettext_lazy("Adjustment")
        REVERSAL = "reversal", gettext_lazy("Reversal")

    date = models.DateField()
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.GENERAL)
    description = models.CharField(max_length=200)
    reference = models.CharField(max_length=80, blank=True, help_text=gettext_lazy("Invoice, contract or bank reference."))
    reverses = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="reversals")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-pk"]
        verbose_name_plural = gettext_lazy("journal entries")

    def __str__(self):
        return f"{self.number} · {self.description}"

    def get_absolute_url(self):
        return reverse("journal_detail", args=[self.pk])

    @property
    def number(self):
        return f"JV-{self.date:%Y}-{self.pk:04d}" if self.pk else "JV-new"

    @property
    def total(self):
        return sum((l.debit for l in self.lines.all()), ZERO)

    @property
    def tone(self):
        return {"opening": "violet", "adjustment": "amber", "reversal": "slate"}.get(self.kind, "indigo")


class JournalLine(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="lines")
    debit = models.DecimalField(max_digits=16, decimal_places=2, default=ZERO, validators=[MinValueValidator(ZERO)])
    credit = models.DecimalField(max_digits=16, decimal_places=2, default=ZERO, validators=[MinValueValidator(ZERO)])
    memo = models.CharField(max_length=160, blank=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.account} Dr {self.debit} Cr {self.credit}"
