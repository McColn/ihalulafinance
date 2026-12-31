"""
Signs people out after a stretch without activity.

The limit is IDLE_TIMEOUT_MINUTES in .env (0 turns it off). Every request a
signed-in person makes counts as activity, except the ones a page makes on its own
(marked X-Background, e.g. the chat asking for news); the page also pings the server
while someone is typing or scrolling without leaving it (see app.js), so a
long form is not lost. The browser counts down too, warns a minute before
the end and signs out on its own, so an unattended screen does not stay open.
"""
import time

from django.utils.translation import gettext
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import urlencode

SESSION_KEY = "_last_activity"
WRITE_EVERY = 30  # seconds: don't save the session on every single request


def idle_seconds():
    return max(0, int(getattr(settings, "IDLE_TIMEOUT_MINUTES", 0) or 0)) * 60


def idle_message():
    minutes = idle_seconds() // 60
    if minutes == 1:
        return gettext("You were signed out after 1 minute without activity. Please sign in again.")
    return gettext("You were signed out after {0} minutes without activity. Please sign in again.").format(minutes)


class IdleTimeoutMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        limit = idle_seconds()
        user = getattr(request, "user", None)
        if limit and user is not None and user.is_authenticated:
            now = time.time()
            last = request.session.get(SESSION_KEY)
            if last is not None and now - last > limit:
                logout(request)
                messages.info(request, idle_message())
                if request.headers.get("x-requested-with") == "fetch" or request.path == reverse("session_ping"):
                    return JsonResponse({"signed_out": True}, status=401)
                url = reverse(settings.LOGIN_URL)
                if request.method == "GET":
                    url += "?" + urlencode({"next": request.get_full_path()})
                return redirect(url)
            background = request.headers.get("x-background") == "1"
            if last is None or (now - last >= WRITE_EVERY and not background):
                request.session[SESSION_KEY] = now
        return self.get_response(request)


class UserLanguageMiddleware:
    """Shows the system in the language saved on the signed-in person's profile, and keeps
    the language cookie in step with it (so the sign-in page matches after signing out)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.utils import translation
        user = getattr(request, "user", None)
        wanted = getattr(user, "language", "") if user is not None and user.is_authenticated else ""
        if wanted and wanted in dict(settings.LANGUAGES) and wanted != translation.get_language():
            translation.activate(wanted)
            request.LANGUAGE_CODE = wanted
        response = self.get_response(request)
        if wanted and request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME) != wanted:
            response.set_cookie(settings.LANGUAGE_COOKIE_NAME, wanted, max_age=settings.LANGUAGE_COOKIE_AGE,
                                samesite="Lax")
        return response
