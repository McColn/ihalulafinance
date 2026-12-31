from django import forms
from django.utils import timezone

from core.forms import MoneyField, MoneyInput, PersonChoiceField
from employees.models import Department, Employee
from payments.forms import clean_attachment

from .models import Asset, AssetCategory, Maintenance
from django.utils.translation import gettext, gettext_lazy

DATE = {"type": "date"}


def date_input():
    return forms.DateInput(attrs=DATE, format="%Y-%m-%d")


def clean_photo(photo):
    if photo and hasattr(photo, "size"):
        if not photo.name.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            raise forms.ValidationError(gettext("Use a JPG, PNG or WebP photo."))
        if photo.size > 5 * 1024 * 1024:
            raise forms.ValidationError(gettext("The photo must be smaller than 5 MB."))
    return photo


def people():
    return Employee.objects.filter(is_active=True).select_related("department").order_by("first_name", "last_name")


class AssetForm(forms.ModelForm):
    SECTIONS = [
        (gettext_lazy("What it is"), "box", ["name", "category", "tag", "brand", "model_name", "serial_number", "condition",
                                "description", "photo"]),
        (gettext_lazy("Where it is and who has it"), "map", ["status", "department", "location", "assigned_to"]),
        (gettext_lazy("Purchase and value"), "wallet", ["purchase_date", "supplier", "invoice_number", "purchase_cost",
                                          "record_purchase", "depreciation", "useful_life_years", "depreciation_rate",
                                          "salvage_value", "current_value", "valued_on"]),
        ("Warranty, insurance and service", "shield", ["warranty_expires", "insurer", "insurance_policy",
                                                       "insurance_expires", "next_service"]),
        (gettext_lazy("Notes and files"), "paperclip", ["notes", "attachment"]),
    ]

    assigned_to = PersonChoiceField(queryset=Employee.objects.none(), required=False, label=gettext_lazy("Assigned to"),
                                    help_text=gettext_lazy("Leave empty if it is in the store or shared."))
    record_purchase = forms.BooleanField(
        label=gettext_lazy("Record the purchase in expenses"), required=False,
        help_text=gettext_lazy("Only if it was not already paid through a payment request or payroll (it would count twice)."))

    class Meta:
        model = Asset
        fields = ["name", "category", "tag", "brand", "model_name", "serial_number", "condition", "description",
                  "photo", "status", "department", "location", "assigned_to", "purchase_date", "supplier",
                  "invoice_number", "purchase_cost", "depreciation", "useful_life_years", "depreciation_rate",
                  "salvage_value", "current_value", "valued_on", "warranty_expires", "insurer", "insurance_policy",
                  "insurance_expires", "next_service", "notes", "attachment"]
        field_classes = {"purchase_cost": MoneyField, "salvage_value": MoneyField, "current_value": MoneyField}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Dell Latitude 5440 laptop")}),
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": gettext_lazy("Specifications, colour, accessories…")}),
            "location": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Head office, 2nd floor, Finance"), "list": "asset-locations"}),
            "brand": forms.TextInput(attrs={"list": "asset-brands"}),
            "supplier": forms.TextInput(attrs={"list": "asset-suppliers"}),
            "purchase_cost": MoneyInput(), "salvage_value": MoneyInput(), "current_value": MoneyInput(),
            "notes": forms.Textarea(attrs={"rows": 3}),
            **{f: date_input() for f in ("purchase_date", "valued_on", "warranty_expires", "insurance_expires",
                                         "next_service")},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = AssetCategory.objects.all()
        self.fields["category"].widget.attrs["data-asset-category"] = ""
        self.fields["department"].queryset = Department.objects.order_by("name")
        self.fields["assigned_to"].queryset = people()
        self.fields["tag"].required = False
        self.fields["status"].choices = [c for c in Asset.Status.choices if c[0] != Asset.Status.DISPOSED] \
            if not (self.instance.pk and self.instance.status == Asset.Status.DISPOSED) else Asset.Status.choices
        if self.instance.pk:
            # Holder and status change through Assign / Return / Change status, so the history stays right.
            for name in ("assigned_to", "status"):
                self.fields.pop(name)
            if self.instance.purchase_expense_id:
                self.fields.pop("record_purchase")
        self.fields["depreciation"].widget.attrs["data-depreciation"] = ""

    @property
    def sections(self):
        for title, icon, names in self.SECTIONS:
            fields = [self[n] for n in names if n in self.fields]
            if fields:
                yield {"title": title, "icon": icon, "fields": fields}

    def clean_tag(self):
        tag = " ".join((self.cleaned_data.get("tag") or "").upper().split())
        if tag and Asset.objects.filter(tag=tag).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(gettext("Another asset already has this tag."))
        return tag

    def clean_photo(self):
        return clean_photo(self.cleaned_data.get("photo"))

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))

    def clean_purchase_date(self):
        day = self.cleaned_data.get("purchase_date")
        if day and day > timezone.localdate():
            raise forms.ValidationError(gettext("The purchase date cannot be in the future."))
        return day

    def clean(self):
        cleaned = super().clean()
        method = cleaned.get("depreciation")
        cost, salvage = cleaned.get("purchase_cost"), cleaned.get("salvage_value")
        if method and method != Asset.Depreciation.NONE:
            if cost is None:
                self.add_error("purchase_cost", gettext("Enter the purchase cost to depreciate it."))
            if not cleaned.get("purchase_date"):
                self.add_error("purchase_date", gettext("Enter the purchase date to depreciate it."))
            if method == Asset.Depreciation.STRAIGHT and not cleaned.get("useful_life_years"):
                self.add_error("useful_life_years", gettext("How many years will it be used?"))
            if method == Asset.Depreciation.REDUCING and not cleaned.get("depreciation_rate"):
                self.add_error("depreciation_rate", gettext("Enter the yearly rate, e.g. 25."))
        if cost is not None and salvage is not None and salvage > cost:
            self.add_error("salvage_value", gettext("The residual value cannot be more than the purchase cost."))
        if cleaned.get("record_purchase") and not cost:
            self.add_error("purchase_cost", gettext("Enter the purchase cost to record it in expenses."))
        if cleaned.get("current_value") is not None and not cleaned.get("valued_on"):
            cleaned["valued_on"] = timezone.localdate()
        return cleaned


class AssignForm(forms.Form):
    person = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Assign to"))
    on = forms.DateField(label=gettext_lazy("Date"), widget=date_input(), initial=timezone.localdate)
    department = forms.ModelChoiceField(Department.objects.none(), required=False,
                                        help_text=gettext_lazy("Empty: the person's own department."))
    location = forms.CharField(max_length=120, required=False,
                               widget=forms.TextInput(attrs={"list": "asset-locations"}))
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2, "placeholder": gettext_lazy("e.g. With charger and bag")}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = people()
        self.fields["department"].queryset = Department.objects.order_by("name")


class ReturnForm(forms.Form):
    condition = forms.ChoiceField(choices=Asset.Condition.choices, label=gettext_lazy("Condition on return"))
    location = forms.CharField(max_length=120, required=False, label=gettext_lazy("Now kept at"),
                               widget=forms.TextInput(attrs={"list": "asset-locations"}))
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class StatusForm(forms.Form):
    status = forms.ChoiceField(choices=[c for c in Asset.Status.choices if c[0] != Asset.Status.DISPOSED])
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}),
                           help_text=gettext_lazy("Why, e.g. reported stolen on 12 Dec (police ref…)."))


class MaintenanceForm(forms.ModelForm):
    record_expense = forms.BooleanField(label=gettext_lazy("Record the cost in expenses"), required=False,
                                        help_text=gettext_lazy("Leave unticked if it was paid through a payment request."))
    status_after = forms.ChoiceField(label=gettext_lazy("Asset status afterwards"), required=False, choices=[
        ("", gettext_lazy("Leave as it is")), (Asset.Status.IN_USE, gettext_lazy("In use")), (Asset.Status.IN_STORE, gettext_lazy("In store · available")),
        (Asset.Status.REPAIR, gettext_lazy("Under repair"))])

    class Meta:
        model = Maintenance
        fields = ["date", "kind", "description", "vendor", "cost", "next_due", "attachment"]
        field_classes = {"cost": MoneyField}
        widgets = {"date": date_input(), "next_due": date_input(), "cost": MoneyInput(),
                   "description": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Replaced the battery and keyboard")})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial.setdefault("date", timezone.localdate())

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))

    def clean(self):
        cleaned = super().clean()
        day, due = cleaned.get("date"), cleaned.get("next_due")
        if day and day > timezone.localdate():
            self.add_error("date", gettext("Record maintenance once it is done; plan the next one with “Next service due”."))
        if day and due and due <= day:
            self.add_error("next_due", gettext("The next service must come after this one."))
        if cleaned.get("record_expense") and not cleaned.get("cost"):
            self.add_error("cost", gettext("Enter the cost to record it in expenses."))
        return cleaned


class DisposeForm(forms.Form):
    on = forms.DateField(label=gettext_lazy("Date"), widget=date_input(), initial=timezone.localdate)
    method = forms.ChoiceField(choices=Asset.Disposal.choices, label=gettext_lazy("How"))
    amount = MoneyField(label=gettext_lazy("Amount received"), required=False, min_value=0, widget=MoneyInput())
    record_income = forms.BooleanField(label=gettext_lazy("Record the amount as money in"), required=False)
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}),
                           help_text=gettext_lazy("Buyer, approval reference, reason… The first line is used as “received from”."))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("on") and cleaned["on"] > timezone.localdate():
            self.add_error("on", gettext("The date cannot be in the future."))
        if cleaned.get("record_income") and not cleaned.get("amount"):
            self.add_error("amount", gettext("Enter the amount received to record it as money in."))
        return cleaned


class CategoryForm(forms.ModelForm):
    class Meta:
        model = AssetCategory
        fields = ["name", "code", "color", "useful_life_years", "description"]
        widgets = {"code": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. IT"), "style": "text-transform:uppercase"})}

    def clean_code(self):
        code = "".join(ch for ch in self.cleaned_data["code"].upper() if ch.isalnum())
        if not code:
            raise forms.ValidationError(gettext("Use letters or digits, e.g. IT or VEH."))
        if AssetCategory.objects.filter(code=code).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(gettext("Another category uses this prefix."))
        return code
