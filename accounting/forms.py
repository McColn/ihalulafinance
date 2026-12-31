from decimal import Decimal

from django import forms

from core.forms import MoneyField, MoneyInput

from .models import Account, JournalEntry, JournalLine
from django.utils.translation import gettext, gettext_lazy

ZERO = Decimal("0.00")


def money(**kw):
    return MoneyField(max_digits=16, decimal_places=2, min_value=0, required=False, widget=MoneyInput(), **kw)


def date_input():
    return forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class AccountChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, a):
        return f"{a.code} · {a.name}"


class JournalForm(forms.ModelForm):
    class Meta:
        model = JournalEntry
        fields = ["date", "kind", "description", "reference"]
        widgets = {"date": date_input(), "description": forms.TextInput(
            attrs={"placeholder": gettext_lazy("e.g. Loan repayment to CRDB, March")})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [c for c in JournalEntry.Kind.choices if c[0] in ("general", "adjustment")]


class LineForm(forms.ModelForm):
    account = AccountChoiceField(Account.objects.none(), empty_label=gettext_lazy("Account…"))
    debit = money()
    credit = money()

    class Meta:
        model = JournalLine
        fields = ["account", "debit", "credit", "memo"]
        widgets = {"memo": forms.TextInput(attrs={"placeholder": gettext_lazy("Note (optional)")})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = Account.objects.filter(is_active=True)
        self.fields["account"].required = False

    def clean(self):
        cleaned = super().clean()
        d, c = cleaned.get("debit") or ZERO, cleaned.get("credit") or ZERO
        cleaned["debit"], cleaned["credit"] = d, c
        if (d or c) and not cleaned.get("account"):
            self.add_error("account", gettext("Choose the account."))
        if d and c:
            self.add_error("credit", gettext("A line is either a debit or a credit."))
        if d < 0 or c < 0:
            raise forms.ValidationError(gettext("Amounts cannot be negative."))
        return cleaned

    @property
    def is_blank(self):
        c = getattr(self, "cleaned_data", {}) or {}
        return not (c.get("debit") or c.get("credit"))


class BaseLineFormSet(forms.BaseModelFormSet):
    def clean(self):
        super().clean()
        if any(f.errors for f in self.forms):
            return
        lines = [f for f in self.forms if not f.is_blank]
        if len(lines) < 2:
            raise forms.ValidationError(gettext("A journal entry needs at least two lines: something debited and something credited."))
        debit = sum((f.cleaned_data["debit"] for f in lines), ZERO)
        credit = sum((f.cleaned_data["credit"] for f in lines), ZERO)
        if debit != credit:
            raise forms.ValidationError(gettext("Debits ({0:,.2f}) and credits ({1:,.2f}) must be equal; the difference is {2:,.2f}.").format(debit, credit, abs(debit - credit)))
        self.totals = (debit, credit)


LineFormSet = forms.modelformset_factory(JournalLine, form=LineForm, formset=BaseLineFormSet, extra=4,
                                         can_delete=False)


class AccountForm(forms.ModelForm):
    class Meta:
        model = Account
        fields = ["code", "name", "type", "section", "description", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.is_system:
            self.fields["type"].disabled = True
            self.fields["is_active"].disabled = True
            self.fields["is_active"].help_text = gettext("The system posts to this account, so it stays in use.")

    def clean(self):
        cleaned = super().clean()
        t, s = cleaned.get("type"), cleaned.get("section")
        if t and s and s not in Account.SECTIONS_OF[t]:
            self.add_error("section", gettext("Choose a section of {0} accounts.").format(dict(Account.Type.choices)[t].lower()))
        return cleaned


class OpeningForm(forms.Form):
    """One debit or credit per balance sheet account; the difference goes to opening balance equity."""
    date = forms.DateField(label=gettext_lazy("Balances on"), widget=date_input(),
                           help_text=gettext_lazy("Usually the day before you started using the system for money."))

    EXCLUDED = ("opening_equity", "ppe", "acc_dep")

    def __init__(self, *args, accounts=(), initial_lines=None, **kwargs):
        super().__init__(*args, **kwargs)
        initial_lines = initial_lines or {}
        self.accounts = [a for a in accounts if a.key not in self.EXCLUDED]
        for a in self.accounts:
            d, c = initial_lines.get(a.pk, (None, None))
            self.fields[f"dr_{a.pk}"] = money(initial=d or None, label=gettext("Debit"))
            self.fields[f"cr_{a.pk}"] = money(initial=c or None, label=gettext("Credit"))

    def rows(self):
        return [{"account": a, "dr": self[f"dr_{a.pk}"], "cr": self[f"cr_{a.pk}"]} for a in self.accounts]

    def clean(self):
        cleaned = super().clean()
        lines = []
        for a in self.accounts:
            d, c = cleaned.get(f"dr_{a.pk}") or ZERO, cleaned.get(f"cr_{a.pk}") or ZERO
            if d and c:
                self.add_error(f"cr_{a.pk}", gettext("Debit or credit, not both."))
            elif d or c:
                lines.append((a, d, c))
        if not lines:
            raise forms.ValidationError(gettext("Enter at least one opening balance."))
        cleaned["lines"] = lines
        return cleaned
