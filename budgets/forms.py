from decimal import Decimal

from django import forms

from core.forms import MoneyField, MoneyInput
from employees.models import Department
from payments.models import PaymentRequest

from .models import BudgetLine, BudgetPeriod
from django.utils.translation import gettext, gettext_lazy


class PeriodForm(forms.ModelForm):
    copy_from = forms.ModelChoiceField(
        queryset=BudgetPeriod.objects.none(), required=False, label=gettext_lazy("Copy budget items from"),
        empty_label=gettext_lazy("Start empty"),
        help_text=gettext_lazy("Every item of that period, with its planned amount, is copied here; you can change them after."))

    class Meta:
        model = BudgetPeriod
        fields = ["name", "start_date", "end_date", "is_closed", "notes"]
        widgets = {"start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            del self.fields["copy_from"]
        else:
            del self.fields["is_closed"]
            self.fields["copy_from"].queryset = BudgetPeriod.objects.all()


class LineForm(forms.ModelForm):
    class Meta:
        model = BudgetLine
        fields = ["department", "name", "category", "planned", "description"]
        field_classes = {"planned": MoneyField}
        widgets = {"planned": MoneyInput(), "category": forms.Select(choices=PaymentRequest.Category.choices),
                   "name": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Office supplies")})}

    def __init__(self, *args, period, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        self.instance.period = period
        self.fields["department"].queryset = Department.objects.order_by("name")
        self.fields["department"].empty_label = gettext("Choose the department…")
        if self.instance.pk and self.instance.requests.exists():
            self.fields["department"].disabled = True
            self.fields["department"].help_text = gettext("Requests are charged to this item, so it stays with its department.")

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean(self):
        cleaned = super().clean()
        dept, name = cleaned.get("department"), cleaned.get("name")
        if dept and name:
            clash = BudgetLine.objects.filter(period=self.period, department=dept, name__iexact=name)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                self.add_error("name", gettext("{0} already has an item called “{1}” in {2}.").format(dept, name, self.period))
        planned = cleaned.get("planned")
        if self.instance.pk and planned is not None:
            from .services import line_with_figures
            line = line_with_figures(self.instance.pk)
            floor = line.used_amount + line.reserved_amount - line.added_amount
            if planned < floor:
                self.add_error("planned", gettext("At least {0:,.2f} is needed: that much is already used or reserved by open requests.").format(floor))
        return cleaned


class AdjustForm(forms.Form):
    KIND = [("add", gettext_lazy("Add funds")), ("reduce", gettext_lazy("Reduce funds"))]
    kind = forms.ChoiceField(choices=KIND, initial="add", widget=forms.RadioSelect, label=gettext_lazy("Change"))
    amount = MoneyField(min_value=Decimal("0.01"), max_digits=16, decimal_places=2, widget=MoneyInput(), label=gettext_lazy("Amount"))
    reason = forms.CharField(widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": gettext_lazy("e.g. Extra printing for the annual audit, approved by the Director.")}),
        label=gettext_lazy("Reason"))

    def signed_amount(self):
        amount = self.cleaned_data["amount"]
        return amount if self.cleaned_data["kind"] == "add" else -amount
