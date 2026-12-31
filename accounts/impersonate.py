"""Log in as another employee ("impersonate") and come back.

The real person's id is kept in the session while they act as someone else; a
banner on every page offers the way back. Signing out ends both.

Starts, returns, sign-outs and everything submitted meanwhile are recorded in
logs/impersonate.log (LOGGING in the settings). What was typed is never recorded.
"""
import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.signals import user_logged_out
from django.dispatch import receiver

log = logging.getLogger("accounts.impersonate")

SESSION_KEY = "impersonator_id"
PERM = "employees.impersonate"


def impersonator_id(request):
    return request.session.get(SESSION_KEY)


def is_impersonating(request):
    return bool(impersonator_id(request))


# Not changes, or recorded elsewhere: returns and sign-outs here, chat actions in chat/views.py.
UNRECORDED = {"session_ping", "login_as_stop", "signout"}


class RecordMiddleware:
    """Records each request that submits something while logged in as someone else."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Read first: the view may end the session.
        real_pk = impersonator_id(request) if request.method not in ("GET", "HEAD", "OPTIONS") else None
        user = request.user if real_pk else None
        who = (user.email, user.pk) if real_pk and user.is_authenticated else None
        response = self.get_response(request)
        name = getattr(request.resolver_match, "url_name", None) or ""
        if who and name not in UNRECORDED and not name.startswith("chat_"):
            to = urlsplit(response.get("Location", "")).path
            log.info("%s %s [%s] status %s%s as %s (pk %s) by pk %s", request.method, request.path, name,
                     response.status_code, f" to {to}" if to else "", *who, real_pk)
        return response


@receiver(user_logged_out)
def _signed_out(sender, request, user, **kwargs):
    """By hand, for inactivity, or because the real account lost the right."""
    real_pk = impersonator_id(request) if hasattr(request, "session") else None
    if real_pk and user is not None:
        log.info("signed out while logged in as %s (pk %s) by pk %s", user.email, user.pk, real_pk)


def can_impersonate(actor, target, request=None):
    """May `actor` log in as `target` right now?"""
    if request is not None and is_impersonating(request):
        return False  # one at a time: go back first
    return (actor.has_perm(PERM) and target.pk != actor.pk and target.is_active
            and (actor.is_superuser or not target.is_superuser))


def _login(request, user):
    login(request, user, backend=settings.AUTHENTICATION_BACKENDS[0])


def start(request, target):
    real = request.user
    _login(request, target)  # a new session: the old one is flushed
    request.session[SESSION_KEY] = real.pk
    log.info("%s (pk %s) logged in as %s (pk %s)", real.email, real.pk, target.email, target.pk)


def stop(request):
    """Back to the real account. Returns it, or None if it may no longer be used."""
    from employees.models import Employee

    real_pk, acted = impersonator_id(request), request.user
    real = Employee.objects.filter(pk=real_pk, is_active=True).first() if real_pk else None
    if real is None or not real.has_perm(PERM):
        return None
    _login(request, real)  # a new session without the marker
    log.info("%s (pk %s) returned from %s (pk %s)", real.email, real.pk, acted.email, acted.pk)
    return real
