from django import forms

from .models import CompanySettings
from .signatures import MAX_BYTES, STAMP_SIZE, clean_image
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy


class MoneyField(forms.DecimalField):
    """A decimal typed with thousands separators: "1,250,000.50" -> 1250000.50."""

    def to_python(self, value):
        if isinstance(value, str):
            value = value.replace(",", "").replace(" ", "").strip()
        return super().to_python(value)


class MoneyInput(forms.TextInput):
    """Plain text so the browser shows the commas the page adds while typing."""

    def __init__(self, attrs=None):
        base = {"inputmode": "decimal", "autocomplete": "off", "data-money": "", "placeholder": "0"}
        super().__init__({**base, **(attrs or {})})

    def format_value(self, value):
        from decimal import Decimal, InvalidOperation
        if value in (None, ""):
            return None
        try:
            number = Decimal(str(value).replace(",", ""))
        except InvalidOperation:
            return value  # show what was typed, with its error
        text = f"{number:,.2f}"
        return text[:-3] if text.endswith(".00") else text


class PersonPicker(forms.Widget):
    """A search box: type part of a name, pick the person from the matches.

    The chosen person's id is posted in a hidden input; every candidate is
    rendered (hidden) in the list and filtered in the browser."""
    template_name = "core/widgets/person_picker.html"

    def __init__(self, attrs=None):
        super().__init__(attrs)
        self.choices = []
        self.roles = {}  # pk -> label shown under the name, e.g. "Ag. Head of Finance · for Rehema"

    def get_context(self, name, value, attrs):
        from core.templatetags.ui import tone
        ctx = super().get_context(name, value, attrs)
        people, selected = [], None
        for choice, _ in self.choices:
            person = getattr(choice, "instance", None)
            if person is None:
                continue
            role = self.roles.get(person.pk) or person.job_title or (
                person.department.name if person.department_id else "")
            item = {"pk": person.pk, "name": person.full_name, "role": role, "initials": person.initials,
                    "tone": tone(person.pk), "photo": person.photo.url if person.photo else "",
                    "search": f"{person.full_name} {role} {person.email}".lower()}
            people.append(item)
            if value not in (None, "") and str(person.pk) == str(value):
                selected = item
        ctx["widget"].update(people=people, selected=selected)
        return ctx


class PersonChoiceField(forms.ModelChoiceField):
    widget = PersonPicker

    def label_from_instance(self, person):
        role = person.job_title or (person.department.name if person.department_id else "")
        return f"{person.full_name} · {role}" if role else person.full_name


class CompanySettingsForm(forms.ModelForm):
    SECTIONS = [
        (gettext_lazy("Identity"), "building", ["logo", "stamp_file", "name", "motto"]),
        (gettext_lazy("Contact details"), "mail", ["email", "phone", "website", "address"]),
        (gettext_lazy("Employee contracts"), "calendar", ["contract_alert_days"]),
        (gettext_lazy("Payroll"), "wallet", ["currency", "nssf_rate", "nhif_rate", "heslb_rate"]),
        (gettext_lazy("Employer contributions"), "receipt", ["employer_nssf_rate", "employer_nhif_rate", "sdl_rate", "wcf_rate"]),
        (gettext_lazy("Budget"), "chart", ["budget_start_month", "budget_months"]),
    ]
    RATE_FIELDS = ["nssf_rate", "nhif_rate", "heslb_rate", "employer_nssf_rate", "employer_nhif_rate",
                   "sdl_rate", "wcf_rate"]

    stamp_file = forms.FileField(label=gettext_lazy("Company stamp"), required=False,
                                 widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg"}))

    class Meta:
        model = CompanySettings
        fields = ["logo", "name", "motto", "email", "phone", "website", "address", "contract_alert_days",
                  "currency", "nssf_rate", "nhif_rate", "heslb_rate",
                  "employer_nssf_rate", "employer_nhif_rate", "sdl_rate", "wcf_rate",
                  "budget_start_month", "budget_months"]
        widgets = {"logo": forms.FileInput(attrs={"accept": "image/*"})}

    def sections(self):
        for title, icon, names in self.SECTIONS:
            yield {"title": title, "icon": icon, "fields": [self[n] for n in names]}

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if logo and hasattr(logo, "size") and logo.size > 2 * 1024 * 1024:
            raise forms.ValidationError(gettext("The logo must be smaller than 2 MB."))
        return logo

    def clean_stamp_file(self):
        upload = self.cleaned_data.get("stamp_file")
        if not upload:
            return None
        if upload.size > MAX_BYTES:
            raise forms.ValidationError(gettext("The picture must be smaller than 3 MB."))
        return clean_image(upload, STAMP_SIZE)

    def clean_contract_alert_days(self):
        days = self.cleaned_data["contract_alert_days"]
        if not 1 <= days <= 365:
            raise forms.ValidationError(gettext("Choose between 1 and 365 days."))
        return days

    def clean_currency(self):
        return self.cleaned_data["currency"].strip().upper()

    def clean(self):
        cleaned = super().clean()
        for name in self.RATE_FIELDS:
            rate = cleaned.get(name)
            if rate is not None and not 0 <= rate <= 100:
                self.add_error(name, gettext("Enter a percentage between 0 and 100."))
        return cleaned
