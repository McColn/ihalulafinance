from django import forms
from django.utils import timezone

from core.forms import MoneyField, MoneyInput
from core.models import CompanySettings
from payments import snippe
from payments.forms import clean_attachment

from . import collect
from .models import Collection, Income
from django.utils.translation import gettext, gettext_lazy


class IncomeForm(forms.ModelForm):
    """Record money that came into the company."""

    class Meta:
        model = Income
        fields = ["date", "category", "title", "received_from", "amount", "method", "account", "reference",
                  "notes", "attachment"]
        field_classes = {"amount": MoneyField}
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "title": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Payment for website project, phase 2")}),
            "received_from": forms.TextInput(attrs={"placeholder": gettext_lazy("Customer, donor, bank…")}),
            "amount": MoneyInput(),
            "account": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. CRDB 0150 123 456"), "list": "bank-options"}),
            "reference": forms.TextInput(attrs={"placeholder": gettext_lazy("Bank ref, M-Pesa code, receipt no.")}),
            "notes": forms.Textarea(attrs={"rows": 3, "placeholder": gettext_lazy("Anything worth knowing later (optional).")}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and not self.instance.pk:
            self.initial.setdefault("date", timezone.localdate())

    def clean_date(self):
        date = self.cleaned_data["date"]
        if date > timezone.localdate():
            raise forms.ValidationError(gettext("Money in cannot be dated in the future."))
        return date

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount is None or amount <= 0:
            raise forms.ValidationError(gettext("Enter an amount above zero."))
        return amount

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))


class CollectForm(forms.ModelForm):
    """Ask a customer's phone for money, through Snippe."""

    class Meta:
        model = Collection
        fields = ["title", "amount", "category", "customer", "phone", "email"]
        field_classes = {"amount": MoneyField}
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Payment for website project, phase 2")}),
            "amount": MoneyInput(),
            "customer": forms.TextInput(attrs={"placeholder": gettext_lazy("First and last name")}),
            "phone": forms.TextInput(attrs={"placeholder": "0712 345 678", "inputmode": "tel", "autocomplete": "off"}),
        }
        help_texts = {"phone": gettext_lazy("M-Pesa, Airtel Money, Mixx by Yas or Halotel. The payment prompt goes to this phone."),
                      "email": gettext_lazy("Snippe asks for it; fill it in if you have it.")}

    def clean_phone(self):
        phone = collect.plain_phone(self.cleaned_data["phone"])
        if not phone:
            raise forms.ValidationError(gettext("Enter a Tanzanian mobile number, e.g. 0712 345 678."))
        return phone

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount is None or amount < collect.MIN_AMOUNT:
            raise forms.ValidationError(gettext("Snippe collects TZS {0:,} or more.").format(collect.MIN_AMOUNT))
        if amount != int(amount):
            raise forms.ValidationError(gettext("Enter whole shillings, without cents."))
        return amount

    def clean(self):
        problem = snippe.problem()
        if problem:
            raise forms.ValidationError(problem)
        if CompanySettings.load().currency != "TZS":
            raise forms.ValidationError(gettext("Snippe collects Tanzanian shillings (TZS) only."))
        return super().clean()
