from django import forms
from django.forms import modelformset_factory

from employees.phone import normalize_phone

from .models import PaymentLine
from django.utils.translation import gettext, gettext_lazy


class LineForm(forms.ModelForm):
    """Where one receiver's money goes. Blanks are allowed while saving; Pay needs every line complete."""

    class Meta:
        model = PaymentLine
        fields = ["method", "institution", "account_name", "account_number", "reference"]
        widgets = {
            "method": forms.Select(attrs={"data-pay-method": ""}),
            "institution": forms.TextInput(attrs={"list": "bank-options", "data-pay-institution": "",
                                                  "placeholder": gettext_lazy("Bank or network")}),
            "account_name": forms.TextInput(attrs={"placeholder": gettext_lazy("Name on the account")}),
            "account_number": forms.TextInput(attrs={"autocomplete": "off", "data-pay-number": "",
                                                     "placeholder": gettext_lazy("Account / phone no.")}),
            "reference": forms.TextInput(attrs={"placeholder": gettext_lazy("Control no. / reference")}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["method"].choices = [("", gettext("Choose…"))] + list(PaymentLine.Method.choices)
        for name in ("institution", "account_name", "account_number", "reference"):
            self.fields[name].required = False

    def clean_account_number(self):
        return " ".join(self.cleaned_data.get("account_number", "").split())

    def clean(self):
        cleaned = super().clean()
        method, number = cleaned.get("method"), cleaned.get("account_number", "")
        if number and not method:
            self.add_error("method", gettext("Choose bank or mobile money."))
        if method == PaymentLine.Method.MOBILE and number:
            phone = normalize_phone(number)
            if not phone:
                self.add_error("account_number", gettext("Enter a valid mobile number, e.g. 0712 345 678."))
            else:
                cleaned["account_number"] = phone
        return cleaned


LineFormSet = modelformset_factory(PaymentLine, form=LineForm, extra=0, can_delete=False)
