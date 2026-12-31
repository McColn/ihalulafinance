from django import forms
from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm

from .backends import find_user
from .models import Role
from .permissions import CATALOG, catalog_permissions, grantable_by, role_keys
from django.utils.translation import gettext, gettext_lazy


class SignInForm(AuthenticationForm):
    remember = forms.BooleanField(label=gettext_lazy("Keep me signed in"), required=False, initial=True)

    error_messages = {
        "invalid_login": gettext_lazy("The email/phone number or password is incorrect."),
        "inactive": gettext_lazy("This account is inactive. Please contact your administrator."),
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"] = forms.CharField(
            label=gettext("Email or phone number"), max_length=254,
            widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "username"}))

    def clean(self):
        try:
            return super().clean()
        except forms.ValidationError:
            user = find_user(self.cleaned_data.get("username"))
            password = self.cleaned_data.get("password")
            if user is not None and not user.is_active and password and user.check_password(password):
                raise forms.ValidationError(self.error_messages["inactive"], code="inactive")
            raise


class RoleForm(forms.ModelForm):
    """Role name and the catalog permissions it grants.

    An editor can only grant or remove permissions they hold themselves;
    permissions of the role outside that set are kept as they are.
    """
    permissions = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = Role
        fields = ["name"]
        labels = {"name": "Role name"}

    def __init__(self, *args, editor, **kwargs):
        super().__init__(*args, **kwargs)
        self.editor = editor
        self.available = catalog_permissions()
        self.grantable = grantable_by(editor) & set(self.available)
        self.fields["permissions"].choices = [(key, key) for key in self.available]
        self.current = role_keys(self.instance) if self.instance.pk else set()
        if not self.is_bound:
            self.initial["permissions"] = sorted(self.current)

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Role.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(gettext("A role with this name already exists."))
        return name

    def groups(self):
        """Permission checkboxes grouped like the catalog, for the template."""
        chosen = set(self.data.getlist("permissions")) if self.is_bound else self.current
        result = []
        for title, icon, perms in CATALOG:
            items = [
                {"key": key, "label": label, "checked": key in chosen, "locked": key not in self.grantable}
                for key, label in perms if key in self.available
            ]
            result.append({"title": title, "icon": icon, "items": items})
        return result

    def save(self, commit=True):
        role = super().save(commit=commit)
        chosen = set(self.cleaned_data["permissions"]) & self.grantable
        kept = self.current - self.grantable
        role.permissions.set([self.available[k] for k in (chosen | kept) if k in self.available])
        return role


class CodeField(forms.CharField):
    """A 6-digit one-time code. Spaces are ignored so "123 456" works too."""

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Verification code")
        kwargs.setdefault("max_length", 12)
        kwargs.setdefault("widget", forms.TextInput(attrs={
            "autocomplete": "one-time-code", "inputmode": "numeric", "pattern": "[0-9 ]*",
            "placeholder": gettext("6-digit code"), "autofocus": True, "class": "auth-code", "maxlength": 7}))
        super().__init__(**kwargs)

    def clean(self, value):
        value = "".join((super().clean(value) or "").split())
        if not (value.isdigit() and len(value) == 6):
            raise forms.ValidationError(gettext("Enter the 6-digit code from the email."))
        return value


class SignInCodeForm(forms.Form):
    code = CodeField()


class ForgotPasswordForm(forms.Form):
    email = forms.EmailField(label=gettext_lazy("Work email"), max_length=254,
                             widget=forms.EmailInput(attrs={"autofocus": True, "autocomplete": "email"}))


class ResetWithCodeForm(SetPasswordForm):
    """The emailed code, then the new password twice."""
    code = CodeField()
    field_order = ["code", "new_password1", "new_password2"]
