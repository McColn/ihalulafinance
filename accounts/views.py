import logging
import secrets
import smtplib
import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views.decorators.http import require_POST

from core import tokens
from core.decorators import perm_required
from core.middleware import idle_message
from core.models import CompanySettings

from employees.models import Employee

from . import impersonate
from .forms import ForgotPasswordForm, ResetWithCodeForm, RoleForm, SignInCodeForm, SignInForm
from .models import Role
from .permissions import CATALOG, LABELS
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy


# --------------------------------------------------------------------------
# Signing in and out, passwords
# --------------------------------------------------------------------------
LOGIN_KEY = "otp_login"     # session: a sign-in waiting for its emailed code
RESET_KEY = "otp_reset"     # session: a forgotten password waiting for its emailed code
RESEND_AFTER = 30           # seconds before another code can be asked for
MAX_RESENDS = 5             # then the person starts again from the beginning
MAX_TRIES = tokens.MAX_ATTEMPTS
MAIL_ERRORS = (smtplib.SMTPException, OSError)
MAIL_FAILED = gettext_lazy("We could not send the code by email just now. Try again in a moment, or ask your administrator.")

log = logging.getLogger(__name__)


def _send_login_code(user, nonce):
    return tokens.issue_by_email(user, "login", nonce, "{code} is your {company} sign-in code",
                                 "finish signing in")


def _send_reset_code(user, nonce):
    return tokens.issue_by_email(user, "password_reset", nonce, "{code} is your {company} password reset code",
                                 "choose a new password")


def _can_resend(request, pending):
    """True if another code may be sent now; adds a message and returns False otherwise."""
    wait = int(RESEND_AFTER - (time.time() - pending["sent"]))
    if wait > 0:
        messages.error(request, gettext("Please wait {0} second{1} before asking for another code.").format(wait, 's' if wait != 1 else ''))
        return False
    return True


class SignInView(auth_views.LoginView):
    """Email (or phone) and password, then, when LOGIN_OTP is on, a code sent to the person's
    email. The person is signed in only once the code is right."""
    template_name = "accounts/signin.html"
    authentication_form = SignInForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        remember = bool(form.cleaned_data.get("remember"))
        if not settings.LOGIN_OTP:
            response = super().form_valid(form)
            if not remember:
                self.request.session.set_expiry(0)  # ends when the browser closes
            return response
        user = form.get_user()
        nonce = secrets.token_hex(16)
        try:
            token = _send_login_code(user, nonce)
        except tokens.TokenError as e:
            form.add_error(None, str(e))
            return self.form_invalid(form)
        except MAIL_ERRORS:
            log.exception("Could not email a sign-in code")
            form.add_error(None, MAIL_FAILED)
            return self.form_invalid(form)
        self.request.session[LOGIN_KEY] = {
            "user": user.pk, "backend": user.backend, "token": token.pk, "nonce": nonce,
            "remember": remember, "next": self.get_success_url(), "sent": time.time(), "resends": 0}
        return redirect("signin_verify")


def signin_verify(request):
    """Second step of signing in: the code from the email."""
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    pending = request.session.get(LOGIN_KEY)
    user = pending and Employee.objects.filter(pk=pending["user"], is_active=True).first()
    if not user:
        request.session.pop(LOGIN_KEY, None)
        messages.error(request, gettext("Your sign-in has expired. Please enter your password again."))
        return redirect(settings.LOGIN_URL)

    form = SignInCodeForm(request.POST if request.method == "POST" and "resend" not in request.POST else None)
    if request.method == "POST" and "resend" in request.POST:
        if pending["resends"] >= MAX_RESENDS:
            request.session.pop(LOGIN_KEY, None)
            messages.error(request, gettext("Too many codes asked for. Please sign in again."))
            return redirect(settings.LOGIN_URL)
        if _can_resend(request, pending):
            try:
                token = _send_login_code(user, pending["nonce"])
            except MAIL_ERRORS:
                log.exception("Could not email a sign-in code")
                messages.error(request, MAIL_FAILED)
            else:
                pending.update(token=token.pk, sent=time.time(), resends=pending["resends"] + 1)
                request.session[LOGIN_KEY] = pending
                messages.success(request, gettext("A new code has been sent to {0}.").format(tokens.masked_email(user.email)))
        return redirect("signin_verify")

    if form.is_valid():
        try:
            tokens.verify(pending["token"], user, "login", pending["nonce"], form.cleaned_data["code"])
        except tokens.TokenError as e:
            form.add_error("code", str(e))
        else:
            del request.session[LOGIN_KEY]
            auth_views.auth_login(request, user, backend=pending["backend"])
            if not pending["remember"]:
                request.session.set_expiry(0)
            return redirect(pending["next"])
    return render(request, "accounts/signin_verify.html", {
        "form": form, "sent_to": tokens.masked_email(user.email), "minutes": tokens.email_minutes()})


@require_POST
def signout(request):
    auth_views.auth_logout(request)
    if request.POST.get("reason") == "idle":
        messages.info(request, idle_message())
    else:
        messages.info(request, gettext("You have signed out."))
    return redirect(settings.LOGOUT_REDIRECT_URL)


# --------------------------------------------------------------------------
# Log in as another employee, and back
# --------------------------------------------------------------------------
@require_POST
@login_required
def login_as(request, pk):
    target = get_object_or_404(Employee, pk=pk)
    if not impersonate.can_impersonate(request.user, target, request):
        raise PermissionDenied
    impersonate.start(request, target)
    messages.info(request, gettext("You are now logged in as {0}. Use \"Back to my account\" at the top when you are done.").format(target.full_name))
    return redirect("home")


@require_POST
@login_required
def login_as_stop(request):
    acted = request.user
    if not impersonate.is_impersonating(request):
        return redirect("home")
    real = impersonate.stop(request)
    if real is None:
        auth_views.auth_logout(request)
        messages.error(request, gettext("Your own account can no longer log in as others. Please sign in again."))
        return redirect(settings.LOGIN_URL)
    messages.success(request, gettext("Welcome back, {0}. You are no longer logged in as {1}.").format(real.first_name, acted.full_name))
    return redirect(acted.get_absolute_url())


def password_reset(request):
    """Forgot password, step 1: the work email. A code is emailed if an active account uses it;
    the page that follows looks the same either way, so it does not reveal who has an account."""
    if request.user.is_authenticated:
        return redirect("password_change")
    form = ForgotPasswordForm(request.POST or None)
    if form.is_valid():
        email = form.cleaned_data["email"].strip()
        user = Employee.objects.filter(email__iexact=email, is_active=True).first()
        nonce = secrets.token_hex(16)
        token_id = None
        if user is not None:
            try:
                token_id = _send_reset_code(user, nonce).pk
            except MAIL_ERRORS:
                log.exception("Could not email a password reset code")
                form.add_error(None, MAIL_FAILED)
                return render(request, "accounts/password_reset.html", {"form": form})
        request.session[RESET_KEY] = {"email": email, "user": user.pk if user else None, "token": token_id,
                                      "nonce": nonce, "sent": time.time(), "resends": 0, "tries": 0}
        return redirect("password_reset_done")
    return render(request, "accounts/password_reset.html", {"form": form})


def password_reset_verify(request):
    """Forgot password, step 2: the emailed code and the new password."""
    pending = request.session.get(RESET_KEY)
    if not pending:
        return render(request, "accounts/password_reset_done.html", {"form": None})
    user = pending["user"] and Employee.objects.filter(pk=pending["user"], is_active=True).first()

    if request.method == "POST" and "resend" in request.POST:
        if pending["resends"] >= MAX_RESENDS:
            request.session.pop(RESET_KEY, None)
            messages.error(request, gettext("Too many codes asked for. Please start again."))
            return redirect("password_reset")
        if _can_resend(request, pending):
            if user:
                try:
                    pending["token"] = _send_reset_code(user, pending["nonce"]).pk
                except MAIL_ERRORS:
                    log.exception("Could not email a password reset code")
                    messages.error(request, MAIL_FAILED)
                    return redirect("password_reset_done")
            pending.update(sent=time.time(), resends=pending["resends"] + 1, tries=0)
            request.session[RESET_KEY] = pending
            messages.success(request, gettext("If an account uses {0}, a new code is on its way.").format(pending['email']))
        return redirect("password_reset_done")

    form = ResetWithCodeForm(user or Employee(email=pending["email"]),
                             request.POST if request.method == "POST" else None)
    if form.is_valid():
        if user:
            try:
                tokens.verify(pending["token"], user, "password_reset", pending["nonce"], form.cleaned_data["code"])
            except tokens.TokenError as e:
                form.add_error("code", str(e))
        else:
            # No such account: behave exactly like a wrong code.
            pending["tries"] += 1
            request.session[RESET_KEY] = pending
            left = MAX_TRIES - pending["tries"]
            form.add_error("code", gettext("Wrong code. {0} tr{1} left.").format(left, 'ies' if left != 1 else 'y') if left > 0
                           else gettext("Too many wrong tries. Request a new code."))
        if not form.errors:
            form.save()
            del request.session[RESET_KEY]
            messages.success(request, gettext("Your password has been reset. You can now sign in."))
            return redirect(settings.LOGIN_URL)
    return render(request, "accounts/password_reset_done.html", {
        "form": form, "email": pending["email"], "minutes": tokens.email_minutes()})


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("signin")

    def form_valid(self, form):
        messages.success(self.request, gettext("Your password has been reset. You can now sign in."))
        return super().form_valid(form)


class PasswordChangeView(auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("profile")

    def dispatch(self, request, *args, **kwargs):
        if impersonate.is_impersonating(request):
            messages.error(request, gettext("You cannot change the password of someone you are logged in as. Go back to your own account first."))
            return redirect("profile")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        messages.success(self.request, gettext("Your password has been changed."))
        return super().form_valid(form)


@login_required
def profile(request):
    return redirect("employee_detail", pk=request.user.pk)


# --------------------------------------------------------------------------
# Roles & permissions
# --------------------------------------------------------------------------
@perm_required("accounts.view_role")
def role_list(request):
    roles = (Role.objects.annotate(member_count=Count("user", distinct=True))
             .prefetch_related("permissions__content_type", "user_set"))
    cards = []
    for role in roles:
        keys = {f"{p.content_type.app_label}.{p.codename}" for p in role.permissions.all()}
        areas = []
        for title, icon, perms in CATALOG:
            held = [label for key, label in perms if key in keys]
            if held:
                areas.append({"title": title, "icon": icon, "count": len(held), "total": len(perms), "labels": held})
        cards.append({
            "role": role,
            "areas": areas,
            "perm_count": len(keys & set(LABELS)),
            "members": list(role.user_set.all()[:5]),
        })
    return render(request, "accounts/role_list.html", {
        "cards": cards,
        "perm_total": len(LABELS),
        "can_add": request.user.has_perm("accounts.add_role"),
        "can_edit": request.user.has_perm("accounts.change_role"),
        "can_delete": request.user.has_perm("accounts.delete_role"),
    })


def _role_form(request, role=None):
    form = RoleForm(request.POST or None, instance=role, editor=request.user)
    if request.method == "POST" and form.is_valid():
        role = form.save()
        messages.success(request, gettext("Role “{0}” has been saved.").format(role.name))
        return redirect("role_list")
    return render(request, "accounts/role_form.html", {"form": form, "role": role})


@perm_required("accounts.add_role")
def role_add(request):
    return _role_form(request)


@perm_required("accounts.change_role")
def role_edit(request, pk):
    return _role_form(request, get_object_or_404(Role, pk=pk))


@require_POST
@perm_required("accounts.delete_role")
def role_delete(request, pk):
    role = get_object_or_404(Role, pk=pk)
    name = role.name
    role.delete()
    messages.success(request, gettext("Role “{0}” has been deleted.").format(name))
    return redirect("role_list")
