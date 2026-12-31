from django import forms
from django.contrib.auth.models import Group

from core.forms import PersonChoiceField
from employees.models import Employee, LeadershipRank
from payments.forms import clean_attachment

from .models import LeaveFlowStep, LeaveType, PublicHoliday
from django.utils.translation import gettext, gettext_lazy


def date_input():
    return forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def people():
    return Employee.objects.filter(is_active=True).select_related("department").order_by("first_name", "last_name")


class TypeChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, t):
        return t.name


class ApplyForm(forms.Form):
    leave_type = TypeChoiceField(LeaveType.objects.none(), label=gettext_lazy("Leave type"), empty_label=gettext_lazy("Choose…"))
    start = forms.DateField(label=gettext_lazy("First day"), widget=date_input())
    end = forms.DateField(label=gettext_lazy("Last day"), widget=date_input())
    reason = forms.CharField(label=gettext_lazy("Reason"), required=False,
                             widget=forms.Textarea(attrs={"rows": 3, "placeholder": gettext_lazy("Optional for annual leave.")}))
    contact = forms.CharField(label=gettext_lazy("Contact while away"), max_length=120, required=False,
                              widget=forms.TextInput(attrs={"placeholder": gettext_lazy("Phone or address")}))
    handover_to = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Work handed over to"), required=False)
    attachment = forms.FileField(label=gettext_lazy("Supporting document"), required=False,
                                 help_text=gettext_lazy("Optional: an invitation, a referral, a letter… Up to 10 MB."))

    def __init__(self, *args, employee, types, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["leave_type"].queryset = LeaveType.objects.filter(pk__in=[t.pk for t in types])
        self.fields["handover_to"].queryset = people().exclude(pk=employee.pk)

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))


class ApplyForForm(ApplyForm):
    """HR records a leave for someone (e.g. sick leave phoned in)."""
    employee = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Employee"))
    field_order = ["employee", "leave_type", "start", "end"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = people()
        self.fields["leave_type"].queryset = LeaveType.objects.filter(is_active=True)
        self.fields["handover_to"].queryset = people()


class ApproveForm(forms.Form):
    leave_type = TypeChoiceField(LeaveType.objects.none(), label=gettext_lazy("Count it against"), empty_label=None,
                                 help_text=gettext_lazy("Change it when the chosen type has too few days left."))
    note = forms.CharField(label=gettext_lazy("Minute"), required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, req=None, types=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["leave_type"].queryset = LeaveType.objects.filter(pk__in=[t.pk for t in types])
        if req is not None and not self.is_bound:
            self.initial["leave_type"] = req.leave_type_id


class ReasonForm(forms.Form):
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))


class CertificateForm(forms.Form):
    certificate = forms.FileField(label=gettext_lazy("Signed certificate"), help_text=gettext_lazy("A photo or scan of the signed form. Up to 10 MB."))
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean_certificate(self):
        return clean_attachment(self.cleaned_data.get("certificate"))


class CheckForm(forms.Form):
    verdict = forms.ChoiceField(choices=[("ok", gettext_lazy("Verified")), ("no", gettext_lazy("Not accepted"))], widget=forms.RadioSelect)
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class AdjustForm(forms.Form):
    employee = PersonChoiceField(queryset=Employee.objects.none())
    leave_type = TypeChoiceField(LeaveType.objects.filter(days_per_year__isnull=False), label=gettext_lazy("Leave type"))
    year = forms.IntegerField(min_value=2000, max_value=2100)
    days = forms.DecimalField(max_digits=6, decimal_places=1, help_text=gettext_lazy("E.g. 5 to add, -2 to take away."))
    reason = forms.CharField(max_length=200, widget=forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Opening balance")}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = people()


# ---------------------------------------------------------------- settings
class LeaveTypeForm(forms.ModelForm):
    class Meta:
        model = LeaveType
        fields = ["name", "code", "color", "days_per_year", "count", "paid", "available_to", "carry_over",
                  "max_per_request", "notice_days", "allow_backdated", "needs_certificate", "certificate_label",
                  "is_active", "order", "description"]

    def clean_code(self):
        code = "".join(ch for ch in self.cleaned_data["code"].upper() if ch.isalnum())
        if not code:
            raise forms.ValidationError(gettext("Use letters, e.g. AL."))
        return code


class FlowStepForm(forms.ModelForm):
    class Meta:
        model = LeaveFlowStep
        fields = ["kind", "rank", "role", "person", "label"]

    person = PersonChoiceField(queryset=Employee.objects.none(), required=False, label=gettext_lazy("Person"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rank"].queryset = LeadershipRank.objects.order_by("level")
        self.fields["role"].queryset = Group.objects.order_by("name")
        self.fields["person"].queryset = people()
        self.fields["kind"].widget.attrs["data-flow-kind"] = ""

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        need = {"rank": "rank", "role": "role", "person": "person"}.get(kind)
        if need and not cleaned.get(need):
            self.add_error(need, gettext("Choose the {0}.").format(need))
        for other in ("rank", "role", "person"):
            if other != need:
                cleaned[other] = None
        return cleaned


class HolidayForm(forms.ModelForm):
    class Meta:
        model = PublicHoliday
        fields = ["date", "name", "every_year"]
        widgets = {"date": date_input()}
