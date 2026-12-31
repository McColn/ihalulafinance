from decimal import Decimal

from django import forms
from django.forms import inlineformset_factory
from django.contrib.auth import password_validation
from django.db.models import Q

from accounts.models import Role
from accounts.permissions import can_assign_role
from core.forms import MoneyField, MoneyInput, PersonChoiceField
from core.signatures import SignatureFields

from .models import ActingAssignment, Department, Employee, LeadershipRank, OtherDeduction
from django.utils.translation import gettext, gettext_lazy

PAY_FIELDS = ["bank_name", "bank_branch", "bank_account_name", "bank_account_number",
              "mobile_money_network", "mobile_money_number"]
from .phone import normalize_phone
from .scope import limited_to


def plain_number(value):
    """Decimal("170000.00") -> 170000 so inputs don't show needless decimals."""
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    return value


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class EmployeeForm(SignatureFields, forms.ModelForm):
    """Add or edit an employee. Access fields (roles, password, superuser)
    appear only for editors allowed to manage access."""

    roles = forms.ModelMultipleChoiceField(queryset=Role.objects.none(), required=False,
                                           widget=forms.CheckboxSelectMultiple)
    password1 = forms.CharField(label=gettext_lazy("Password"), required=False, strip=False,
                                widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
                                help_text=gettext_lazy("Optional. Without a password the employee can use “Forgot password”."))
    password2 = forms.CharField(label=gettext_lazy("Confirm password"), required=False, strip=False,
                                widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    SECTIONS = [
        (gettext_lazy("Personal details"), "user", ["photo", "first_name", "last_name", "email", "phone", "gender",
                                      "date_of_birth", "address"]),
        (gettext_lazy("Employment"), "briefcase", ["department", "job_title", "rank", "employment_type", "manager",
                                     "date_joined", "is_active"]),
        (gettext_lazy("Contract"), "calendar", ["contract_start", "contract_end"]),
        (gettext_lazy("Salary & deductions"), "wallet", ["gross_salary", "deduct_nssf", "deduct_paye", "deduct_heslb", "deduct_nhif"]),
        (gettext_lazy("Salary payment account"), "banknote", PAY_FIELDS),
        (gettext_lazy("Emergency contact & notes"), "heart", ["emergency_contact_name", "emergency_contact_phone", "notes"]),
        (gettext_lazy("Access"), "shield", ["roles", "is_superuser", "password1", "password2"]),
        (gettext_lazy("Signature"), "edit", ["signature_data", "signature_file", "remove_signature"]),
    ]

    class Meta:
        model = Employee
        fields = ["photo", "first_name", "last_name", "email", "phone", "gender", "date_of_birth", "address",
                  "department", "job_title", "rank", "employment_type", "manager", "date_joined", "is_active",
                  "contract_start", "contract_end", "gross_salary", "deduct_nssf", "deduct_paye", "deduct_heslb",
                  "deduct_nhif", *PAY_FIELDS, "emergency_contact_name", "emergency_contact_phone", "notes", "is_superuser"]
        widgets = {
            "date_of_birth": DateInput(),
            "date_joined": DateInput(),
            "contract_start": DateInput(),
            "contract_end": DateInput(),
            "notes": forms.Textarea(attrs={"rows": 3}),
            "photo": forms.FileInput(attrs={"accept": "image/*"}),
            "gross_salary": MoneyInput(attrs={"placeholder": "0.00", "data-gross": ""}),
            "bank_name": forms.TextInput(attrs={"list": "bank-options", "placeholder": gettext_lazy("e.g. CRDB Bank")}),
            "bank_account_number": forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
            "mobile_money_network": forms.TextInput(attrs={"list": "network-options", "placeholder": gettext_lazy("e.g. M-Pesa")}),
            "mobile_money_number": forms.TextInput(attrs={"inputmode": "tel", "placeholder": "0712 345 678"}),
        }
        field_classes = {"gross_salary": MoneyField}
        labels = {
            "is_active": "Active (can sign in)",
            "is_superuser": "Full access (superuser)",
            "date_joined": "Date joined",
        }
        help_texts = {"is_superuser": "Has every permission, whatever their roles."}

    def __init__(self, *args, editor, **kwargs):
        super().__init__(*args, **kwargs)
        self.editor = editor
        is_self = self.instance.pk == editor.pk
        self.fields["department"].empty_label = gettext("No department")
        limited = limited_to(editor)
        if limited is not None:
            # A head of department keeps people in their own department(s).
            keep = [d.pk for d in limited] + ([self.instance.department_id] if self.instance.department_id else [])
            self.fields["department"].queryset = Department.objects.filter(pk__in=keep)
            self.fields["department"].required = not is_self
        self.fields["manager"].empty_label = gettext("Nobody")
        self.fields["manager"].queryset = Employee.objects.filter(
            Q(is_active=True) | Q(pk=self.instance.manager_id)).exclude(pk=self.instance.pk)
        self.fields["gender"].choices = [("", gettext("Not specified"))] + list(Employee.Gender.choices)
        if not self.instance.pk:
            self.fields["is_active"].initial = True

        self.manages_access = editor.is_superuser or editor.has_perm("employees.manage_access")
        if self.manages_access:
            self.assignable = [r for r in Role.objects.all() if can_assign_role(editor, r)]
            self.fields["roles"].queryset = Role.objects.filter(pk__in=[r.pk for r in self.assignable])
            if self.instance.pk:
                self.initial["roles"] = list(self.instance.groups.values_list("pk", flat=True))
        else:
            del self.fields["roles"]
        if self.manages_access:
            # Rank decides who may approve money, so it is guarded like roles.
            from .ranks import lowest
            base = lowest()
            self.fields["rank"].required = False
            self.fields["rank"].queryset = LeadershipRank.objects.order_by("level")
            self.fields["rank"].empty_label = None  # every choice is a real rank; nobody is "blank"
            if not self.instance.pk and base:
                self.initial.setdefault("rank", base.pk)
            self.fields["rank"].label_from_instance = lambda r: f"{r.name}{' · final approval' if r.can_approve else ''}"
        else:
            del self.fields["rank"]
        if not self.manages_access or self.instance.pk:
            del self.fields["password1"], self.fields["password2"]
        if not editor.is_superuser:
            del self.fields["is_superuser"]
        self.manages_salary = editor.has_perm("employees.change_salary")
        if self.manages_salary and self.instance.gross_salary is not None:
            self.initial["gross_salary"] = plain_number(self.instance.gross_salary)
        if not self.manages_salary:
            # Where a salary is paid is guarded like the salary itself.
            for name in ("gross_salary", "deduct_nssf", "deduct_paye", "deduct_heslb", "deduct_nhif", *PAY_FIELDS):
                del self.fields[name]
        if is_self:
            # Nobody can lock themselves out.
            self.fields["is_active"].disabled = True
            if "is_superuser" in self.fields:
                self.fields["is_superuser"].disabled = True

    def sections(self):
        for title, icon, names in self.SECTIONS:
            fields = [self[name] for name in names if name in self.fields]
            if fields:
                yield {"title": title, "icon": icon, "fields": fields, "is_salary": icon == "wallet",
                       "is_signature": icon == "edit"}

    def clean_rank(self):
        if "rank" not in self.data:  # not on the form that was sent: keep what they have
            return self.instance.rank
        return self.cleaned_data.get("rank")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if Employee.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(gettext("Another employee already uses this email address."))
        return email

    def clean_phone(self):
        raw = self.cleaned_data.get("phone")
        if not raw:
            return None
        phone = normalize_phone(raw)
        if not phone:
            raise forms.ValidationError(gettext("Enter a valid phone number, e.g. 0712 345 678 or +255712345678."))
        if Employee.objects.filter(phone=phone).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(gettext("Another employee already uses this phone number."))
        return phone

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if photo and hasattr(photo, "size") and photo.size > 3 * 1024 * 1024:
            raise forms.ValidationError(gettext("The photo must be smaller than 3 MB."))
        return photo

    def clean_bank_account_number(self):
        return " ".join(self.cleaned_data.get("bank_account_number", "").split())

    def clean_mobile_money_number(self):
        raw = self.cleaned_data.get("mobile_money_number", "")
        if not raw:
            return ""
        number = normalize_phone(raw)
        if not number:
            raise forms.ValidationError(gettext("Enter a valid mobile number, e.g. 0712 345 678."))
        return number

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("bank_account_number") and not cleaned.get("bank_name", "").strip():
            self.add_error("bank_name", gettext("Which bank holds this account?"))
        if cleaned.get("mobile_money_number") and not cleaned.get("mobile_money_network", "").strip():
            self.add_error("mobile_money_network", gettext("Which network is this number on?"))
        start, end = cleaned.get("contract_start"), cleaned.get("contract_end")
        if end and not start:
            cleaned["contract_start"] = start = cleaned.get("date_joined")
        if start and end and end < start:
            self.add_error("contract_end", gettext("The due date must be after the start date."))
        self.clean_signature(cleaned)
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 or p2:
            if p1 != p2:
                self.add_error("password2", gettext("The two passwords do not match."))
            else:
                try:
                    password_validation.validate_password(p1, self.instance)
                except forms.ValidationError as error:
                    self.add_error("password1", error)
        return cleaned

    def save(self, commit=True):
        employee = super().save(commit=False)
        if not employee.pk:
            if self.cleaned_data.get("password1"):
                employee.set_password(self.cleaned_data["password1"])
            else:
                employee.set_unusable_password()
        employee.save()
        self.apply_signature(employee)
        if "roles" in self.fields:
            assignable = {r.pk for r in self.assignable}
            kept = [pk for pk in employee.groups.values_list("pk", flat=True) if pk not in assignable]
            employee.groups.set(list(self.cleaned_data["roles"]) + kept)
        return employee


class OtherDeductionForm(forms.ModelForm):
    class Meta:
        model = OtherDeduction
        fields = ["name", "kind", "value"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. SACCOS, salary advance")}),
            "value": MoneyInput(attrs={"placeholder": "0.00"}),
        }
        field_classes = {"value": MoneyField}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["value"] = plain_number(self.instance.value)

    def clean_name(self):
        return self.cleaned_data["name"].strip()

    def clean(self):
        cleaned = super().clean()
        kind, value = cleaned.get("kind"), cleaned.get("value")
        if value is not None and value <= 0:
            self.add_error("value", gettext("Enter an amount above zero."))
        elif kind == OtherDeduction.Kind.PERCENT and value is not None and value > 100:
            self.add_error("value", gettext("A percentage cannot be more than 100."))
        return cleaned


DeductionFormSet = inlineformset_factory(
    Employee, OtherDeduction, form=OtherDeductionForm, extra=0, can_delete=True, max_num=20, validate_max=True)


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ["name", "code", "head", "color", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3}), "color": forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["head"].queryset = Employee.objects.filter(Q(is_active=True) | Q(pk=self.instance.head_id))
        self.fields["head"].empty_label = gettext("Nobody yet")

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Department.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(gettext("A department with this name already exists."))
        return name

    def clean_code(self):
        return self.cleaned_data["code"].strip().upper()


class ActingForm(forms.ModelForm):
    """Appoint an acting leader (Ag. / Kaimu) for a period."""
    leader = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Leader who will be away"))
    acting = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Acting person (Ag.)"),
                               help_text=gettext_lazy("They are offered in the leader's place and can act on their desk."))

    class Meta:
        model = ActingAssignment
        fields = ["leader", "acting", "start_date", "end_date", "reason"]
        widgets = {"start_date": DateInput(), "end_date": DateInput(),
                   "reason": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Annual leave, official travel")})}

    def __init__(self, *args, user, **kwargs):
        from .ranks import is_leader, leaders_queryset
        super().__init__(*args, **kwargs)
        leaders = leaders_queryset().filter(is_active=True).select_related("department", "rank")
        self.manages_all = user.has_perm("employees.manage_acting")
        if not self.manages_all:
            leaders = leaders.filter(pk=user.pk)  # a leader appoints their own stand-in
        self.fields["leader"].queryset = leaders
        self.fields["acting"].queryset = Employee.objects.filter(is_active=True).select_related("department")
        if not self.is_bound and is_leader(user):
            self.initial.setdefault("leader", user.pk)

    def clean(self):
        from django.utils import timezone
        cleaned = super().clean()
        leader, acting = cleaned.get("leader"), cleaned.get("acting")
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if leader and acting and leader.pk == acting.pk:
            self.add_error("acting", gettext("Choose someone other than the leader."))
        if start and end:
            if end < start:
                self.add_error("end_date", gettext("The end date must be on or after the start date."))
            elif end < timezone.localdate():
                self.add_error("end_date", gettext("The end date cannot be in the past."))
            elif leader and ActingAssignment.objects.filter(leader=leader, start_date__lte=end,
                                                            end_date__gte=start).exists():
                self.add_error("start_date", gettext("{0} already has an acting person in these dates.").format(leader.full_name))
        return cleaned


class LeadershipRankForm(forms.ModelForm):
    class Meta:
        model = LeadershipRank
        fields = ["name", "level", "scope", "can_approve", "for_department_heads", "color", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3}), "color": forms.RadioSelect,
                   "scope": forms.RadioSelect,
                   "name": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Supervisor, Deputy Director")})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk and not self.is_bound:
            top = LeadershipRank.objects.order_by("-level").first()
            self.initial.setdefault("level", (top.level + 10) if top else 10)

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if LeadershipRank.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(gettext("A rank with this name already exists."))
        return name

    def clean_level(self):
        level = self.cleaned_data["level"]
        clash = LeadershipRank.objects.filter(level=level).exclude(pk=self.instance.pk).first()
        if clash:
            raise forms.ValidationError(gettext("“{0}” already uses level {1}. Each rank needs its own level.").format(clash.name, level))
        return level

    def clean(self):
        cleaned = super().clean()
        others_approve = LeadershipRank.objects.filter(can_approve=True).exclude(pk=self.instance.pk).exists()
        if self.instance.pk and self.instance.can_approve and not cleaned.get("can_approve") and not others_approve:
            self.add_error("can_approve", gettext("At least one rank must give the final approval, or payment requests could never be approved."))
        return cleaned
