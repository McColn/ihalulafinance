import json

from django.conf import settings
from django import forms
from django.db.models import Q
from django.utils import timezone

from core.forms import MoneyField, MoneyInput, PersonChoiceField
from employees.models import Employee

from . import payouts, snippe
from .models import PaymentRequest
from django.utils.translation import gettext, gettext_lazy

ALLOWED_TYPES = (".pdf", ".png", ".jpg", ".jpeg", ".doc", ".docx", ".xls", ".xlsx")
MAX_SIZE = 10 * 1024 * 1024


def clean_attachment(file):
    if not file:
        return file
    if not file.name.lower().endswith(ALLOWED_TYPES):
        raise forms.ValidationError(gettext("Attach a PDF, image, Word or Excel file."))
    if file.size > MAX_SIZE:
        raise forms.ValidationError(gettext("The file must be smaller than 10 MB."))
    return file


class BudgetSelect(forms.Select):
    """Budget items with what is left on each; finished items cannot be picked."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        line = getattr(value, "instance", None)
        if line is not None:
            option["attrs"].update({"data-department": str(line.department_id),
                                    "data-available": f"{line.available:.2f}", "data-total": f"{line.total:.2f}",
                                    "data-used": f"{line.used_amount + line.reserved_amount:.2f}"})
            if line.available <= 0 and not selected:
                option["attrs"]["disabled"] = True
        return option


class BudgetLineField(forms.ModelChoiceField):
    widget = BudgetSelect
    show_department = False

    def label_from_instance(self, line):
        left = f"{line.available:,.2f}".replace(".00", "")
        name = f"{line.department.name} · {line.name}" if self.show_department else line.name
        return f"{name} — {'finished' if line.available <= 0 else left + ' left'}"


ACCOUNT_KINDS = ("bank", "mobile", "lipa")


def check_account(form, cleaned, method, institution, name, number):
    """An account that can be paid into: whose it is, where, and a valid number. The arguments are field names."""
    from employees.phone import normalize_phone
    kind = cleaned.get(method)
    if kind not in ACCOUNT_KINDS:
        return
    if not (cleaned.get(institution) or "").strip():
        form.add_error(institution, gettext("Which bank or network?"))
    if not (cleaned.get(name) or "").strip():
        form.add_error(name, gettext("Whose account is it?"))
    value = " ".join((cleaned.get(number) or "").split())
    if not value:
        form.add_error(number, gettext("Enter the account or phone number."))
    elif kind == "mobile":
        phone = normalize_phone(value)
        if not phone:
            form.add_error(number, gettext("Enter a valid mobile number, e.g. 0712 345 678."))
        value = phone or value
    elif kind == "lipa":
        value = value.replace(" ", "")
        if not (value.isascii() and value.isdigit()):
            form.add_error(number, gettext("A Lipa namba has digits only."))
    cleaned[number] = value


class RequestForm(forms.ModelForm):
    department = forms.ModelChoiceField(queryset=None, label=gettext_lazy("Department"), required=True,
                                        empty_label=gettext_lazy("Choose the department…"))
    send_to = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Send to"),
                                help_text=gettext_lazy("The next leader up in your department."))
    pay_to = forms.ChoiceField(label=gettext_lazy("Who should be paid?"), required=False,
                               choices=PaymentRequest.PayTo.choices, initial="employee",
                               widget=forms.Select(attrs={"data-request-pay-to": ""}))
    supplier_name = forms.CharField(label=gettext_lazy("Account name"), max_length=160, required=False)
    supplier_method = forms.ChoiceField(label=gettext_lazy("Account type"), required=False, choices=[
        ("bank", gettext_lazy("Bank")), ("mobile", gettext_lazy("Mobile money")), ("lipa", gettext_lazy("Lipa namba"))],
        widget=forms.Select(attrs={"data-pay-method": ""}))
    supplier_institution = forms.CharField(label=gettext_lazy("Bank or network"), max_length=80, required=False,
                                           widget=forms.TextInput(attrs={"list": "bank-options", "data-pay-institution": ""}))
    supplier_account = forms.CharField(label=gettext_lazy("Account number"), max_length=40, required=False,
                                       widget=forms.TextInput(attrs={"data-pay-number": "", "autocomplete": "off"}))
    attachment = forms.FileField(required=False, help_text=gettext_lazy("Quotation, invoice or other support. Up to 10 MB."))

    class Meta:
        model = PaymentRequest
        fields = ["title", "department", "budget_line", "category", "amount", "purpose"]
        field_classes = {"amount": MoneyField, "budget_line": BudgetLineField}
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Printer toner for the Finance office")}),
            "amount": MoneyInput(),
            "purpose": forms.Textarea(attrs={"rows": 4, "placeholder": gettext_lazy("Explain what the money is for and why it is needed.")}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        from budgets import services as budget
        from core.templatetags.ui import masked
        from .services import send_options
        account = next(iter(user.pay_accounts().values()), None)
        self.fields["pay_to"].help_text = (
            gettext("Your own account is the one on your profile: {0} {1}.").format(account["institution"], masked(account["account_number"]))
            if account else gettext("Your profile has no bank or mobile money account yet: ask HR to add it, or the accountant will ask you for it."))
        self.no_department = False
        self.budget_period = budget.open_period()
        if self.budget_period is None:
            del self.fields["budget_line"]  # no budget planned yet: requests are not charged to one
            del self.fields["department"]
        else:
            # The department comes first: the user's own, fixed, unless they may charge any department.
            # The budget list then shows only that department's items.
            from employees.models import Department
            del self.fields["category"]  # the kind of expense comes from the budget item
            dept_field = self.fields["department"]
            self.picks_department = budget.picks_any_department(user)
            with_lines = budget.BudgetLine.objects.filter(period=self.budget_period).values("department_id")
            if self.picks_department:
                dept_field.queryset = Department.objects.filter(
                    Q(pk__in=with_lines) | Q(pk=user.department_id or 0)).order_by("name")
                dept_field.help_text = gettext("You may request against any department's budget.")
            else:
                dept_field.queryset = Department.objects.filter(pk=user.department_id)
                dept_field.disabled = True
                dept_field.help_text = gettext("Your department. Requests are charged to its budget.")
            dept_field.widget.attrs["data-budget-department"] = ""
            if not user.department_id:
                self.no_department = True
                dept_field.error_messages["required"] = gettext("Provide this employee's department in their profile first.")
            if user.department_id:
                dept_field.initial = user.department_id
            department = None
            if self.is_bound and self.picks_department:
                try:
                    department = dept_field.clean(self.data.get(self.add_prefix("department")))
                except forms.ValidationError:
                    department = None
            elif user.department_id:
                department = user.department
            field = self.fields["budget_line"]
            if self.picks_department and not self.is_bound:
                field.queryset = budget.lines_for(user)  # all, the page filters them by department
            else:
                field.queryset = budget.lines_for(user, department=department) if department else \
                    budget.lines_for(user).none()
            field.queryset = field.queryset.order_by("department__name", "name")
            field.required = True
            field.empty_label = gettext("Choose the budget item…")
            field.help_text = gettext("Budget items of the department above for {0}.").format(self.budget_period)
            field.widget.attrs["data-budget-select"] = ""
            shown = field.queryset.filter(department_id=user.department_id) if (
                self.picks_department and user.department_id and not self.is_bound) else field.queryset
            self.no_budget_lines = not shown.exists() and not self.picks_department and not self.no_department
        options = send_options(user)
        limit_people(self.fields["send_to"], options)
        self.has_options = bool(options)
        if not self.is_bound:
            ids = [p.pk for p, _ in options]
            if user.manager_id in ids:
                self.initial["send_to"] = user.manager_id
            elif len(ids) == 1:
                self.initial["send_to"] = ids[0]

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))

    def clean(self):
        cleaned = super().clean()
        line, amount = cleaned.get("budget_line"), cleaned.get("amount")
        if line is not None:
            self.instance.category = line.category
            if line.available <= 0:
                self.add_error("budget_line", gettext("The budget for “{0}” is finished. Ask the accountant to add funds to this budget item before requesting.").format(line.name))
            elif amount and amount > line.available:
                left = f"{line.available:,.2f}".replace(".00", "")
                self.add_error("amount", gettext("Only {0} is left on “{1}”. Lower the amount, or ask the accountant to add funds to this budget item.").format(left, line.name))
        req = self.instance
        req.pay_to = cleaned["pay_to"] = cleaned.get("pay_to") or "employee"
        if req.pay_to == "supplier":
            cleaned["supplier_method"] = cleaned.get("supplier_method") or "bank"
            check_account(self, cleaned, "supplier_method", "supplier_institution", "supplier_name", "supplier_account")
            req.payee = (cleaned.get("supplier_name") or "").strip()
            req.payee_method = cleaned["supplier_method"]
            req.payee_institution = (cleaned.get("supplier_institution") or "").strip()
            req.payee_account = cleaned.get("supplier_account") or ""
        return cleaned


def limit_people(field, options):
    """Offer only these people [(person, acting_for)], each labelled with their role or "Ag. ..."."""
    from employees.ranks import label
    field.queryset = (Employee.objects.filter(pk__in=[p.pk for p, _ in options]).select_related("department")
                      .order_by("first_name", "last_name"))
    field.widget.roles = {p.pk: label(p, acting_for) for p, acting_for in options}


class ForwardForm(forms.Form):
    send_to = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Forward to"),
                                help_text=gettext_lazy("Only the next leader up can be chosen."))
    note = forms.CharField(label=gettext_lazy("Your minute"), required=False, widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": gettext_lazy("e.g. Recommended. The quotation is the lowest of three.")}))
    attachment = forms.FileField(required=False)

    def __init__(self, *args, user, req=None, **kwargs):
        from .services import Status, send_options
        super().__init__(*args, **kwargs)
        limit_people(self.fields["send_to"], send_options(user, req))
        if req is not None and req.status == Status.APPROVED:
            self.fields["send_to"].label = gettext("Pass to")
            self.fields["send_to"].help_text = gettext("A fellow payment officer.")

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))


class ApproveForm(forms.Form):
    payer = PersonChoiceField(queryset=Employee.objects.none(), label=gettext_lazy("Send to the accountant"),
                              help_text=gettext_lazy("Who pays it: only people allowed to initiate payments are listed. They complete the payment; the amount cannot be changed."))
    note = forms.CharField(label=gettext_lazy("Your minute"), required=False, widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": gettext_lazy("e.g. Approved. Pay from the operations account.")}))
    attachment = forms.FileField(required=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        from .services import payment_officers
        self.fields["payer"].queryset = payment_officers()

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))


class CancelForm(forms.Form):
    reason = forms.CharField(label=gettext_lazy("Reason"), widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": gettext_lazy("Why should this request stop here?")}))


class ReceiptForm(forms.Form):
    """The requester uploads the receipt of a paid request."""
    receipt = forms.FileField(label=gettext_lazy("Receipt"), help_text=gettext_lazy("Photo or scan of the receipt or invoice marked paid."))
    note = forms.CharField(label=gettext_lazy("Note"), required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean_receipt(self):
        return clean_attachment(self.cleaned_data.get("receipt"))


class PrepareForm(forms.Form):
    """The accountant enters how and where the money goes. The amount is not here: it stays as approved.

    Paid to the employee who asked, the account comes from their profile (bank first, else mobile money;
    changing the method switches between them, see app.js). Every detail can be changed for this payment."""
    pay_to = forms.ChoiceField(label=gettext_lazy("Pay to"), required=False,
                               choices=[("employee", ""), ("other", gettext_lazy("A supplier or someone else"))])
    method = forms.ChoiceField(label=gettext_lazy("Pay by"), choices=PaymentRequest.Method.choices,
                               widget=forms.Select(attrs={"data-pay-method": ""}))
    institution = forms.CharField(label=gettext_lazy("Bank or network"), max_length=80, required=False,
                                  widget=forms.TextInput(attrs={"list": "bank-options", "data-pay-institution": "",
                                                                "placeholder": gettext_lazy("e.g. CRDB Bank")}))
    account_name = forms.CharField(label=gettext_lazy("Account name"), max_length=170, required=False,
                                   widget=forms.TextInput(attrs={"data-pay-name": ""}))
    account_number = forms.CharField(label=gettext_lazy("Account or phone number"), max_length=40, required=False,
                                     widget=forms.TextInput(attrs={"data-pay-number": "", "autocomplete": "off"}))
    reference = forms.CharField(label=gettext_lazy("Reference"), max_length=80, required=False,
                                help_text=gettext_lazy("Invoice, control number or cheque number, if any."))
    note = forms.CharField(label=gettext_lazy("Note"), required=False, widget=forms.Textarea(attrs={"rows": 2}))
    attachment = forms.FileField(label=gettext_lazy("Invoice or other support"), required=False)
    receipt_required = forms.BooleanField(
        label=gettext_lazy("Receipt required after payment"), required=False,
        help_text=gettext_lazy("Once paid, the requester is asked to upload the receipt, and it shows as missing until they do."))

    via_snippe = forms.BooleanField(
        label=gettext_lazy("Send the money with Snippe"), required=False, widget=forms.CheckboxInput(attrs={"data-via-snippe": ""}),
        help_text=gettext_lazy("The money is sent as soon as you complete the payment. Untick it if you pay by hand, outside this system."))

    def __init__(self, *args, req=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.req = req
        if not snippe.enabled():
            del self.fields["via_snippe"]
        if req is None:
            return
        person = req.requested_by
        accounts = person.pay_accounts()
        field = self.fields["pay_to"]
        field.choices = [("employee", gettext("{0} (employee)").format(person.full_name)), field.choices[1]]
        supplier = {"method": req.payee_method, "institution": req.payee_institution, "account_name": req.payee,
                    "account_number": req.payee_account} if req.payee_account else None
        field.widget.attrs["data-pay-to"] = json.dumps({"name": person.full_name, "accounts": accounts, "supplier": supplier})
        field.help_text = (gettext("The supplier's account below is the one written on the request. You can change any detail for this payment.")
                           if supplier else gettext("The employee's account comes from their profile. You can change any detail for this payment; the profile stays as it is.")
                           if accounts else gettext("{0} has no bank or mobile money account on their profile: type it below.").format(person.full_name))
        if self.is_bound:
            return
        if req.payment_method:  # correcting what was entered
            known = [x["account_number"] for x in accounts.values()]
            theirs = req.pay_account_number in known if req.pay_account_number else req.pay_account_name == person.full_name
            start = {"pay_to": "employee" if theirs else "other", "method": req.payment_method,
                     "institution": req.pay_institution, "account_name": req.pay_account_name,
                     "account_number": req.pay_account_number}
        elif supplier:  # as written on the request
            start = {"pay_to": "other", **supplier}
        elif req.payee and req.payee != person.full_name:  # the request names someone else
            start = {"pay_to": "other", "method": "bank", "account_name": req.payee}
        else:
            method = next(iter(accounts), "bank")
            start = {"pay_to": "employee", "method": method,
                     **accounts.get(method, {"account_name": person.full_name})}
        self.initial.update(start, receipt_required=req.receipt_required, reference=req.payment_reference,
                            via_snippe=req.via_snippe if req.payment_method else not payouts.amount_problem(req.amount, req.currency))

    def clean(self):
        cleaned = super().clean()
        check_account(self, cleaned, "method", "institution", "account_name", "account_number")
        cleaned["via_snippe"] = bool(cleaned.get("via_snippe")) and cleaned.get("method") in payouts.METHODS
        if cleaned["via_snippe"] and self.req is not None and not self.errors:
            problem = snippe.problem() or payouts.amount_problem(self.req.amount, self.req.currency)
            if problem:
                self.add_error("via_snippe", problem)
            else:
                try:
                    payouts.recipient(cleaned["method"], cleaned["institution"], cleaned["account_name"], cleaned["account_number"])
                except payouts.Unpayable as error:
                    self.add_error(error.field, str(error))
        return cleaned

    def clean_attachment(self):
        return clean_attachment(self.cleaned_data.get("attachment"))


class ReleaseForm(forms.Form):
    """The accountant completes the payment with the SMS code."""
    code = forms.CharField(label=gettext_lazy("SMS payment code"), max_length=6, widget=forms.TextInput(attrs={
        "inputmode": "numeric", "autocomplete": "one-time-code", "class": "otp-input", "placeholder": "••••••"}),
        help_text=gettext_lazy("The 6-digit code sent to your phone (for now, the server console)."))
    note = forms.CharField(label=gettext_lazy("Note"), required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not settings.PAYMENT_OTP:  # it then carries what the page showed (services.fingerprint)
            self.fields["code"] = forms.CharField(required=False, widget=forms.HiddenInput)
