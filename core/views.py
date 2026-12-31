from django.http import HttpResponse
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from .decorators import perm_required
from .forms import CompanySettingsForm
from .models import CompanySettings
from .signatures import replace_image, serve_png
from django.utils.translation import gettext
from core.dates import local_date


@login_required
def home(request):
    return redirect("dashboard")


@login_required
def dashboard(request):
    """Overview for everyone signed in; each section shows only what this person may see."""
    from . import dashboard as board
    return render(request, "core/dashboard.html", board.build(request.user))


@perm_required("core.change_companysettings")
def company_settings(request):
    company = CompanySettings.load()
    form = CompanySettingsForm(request.POST or None, request.FILES or None, instance=company)
    if request.method == "POST" and form.is_valid():
        if request.POST.get("remove_logo") and not request.FILES.get("logo") and company.logo:
            company.logo.delete(save=False)
            form.instance.logo = ""
        form.save()
        if form.cleaned_data.get("stamp_file"):
            replace_image(company, "stamp", form.cleaned_data["stamp_file"])
        elif request.POST.get("remove_stamp") and company.stamp:
            company.stamp.delete(save=False)
            company.save(update_fields=["stamp"])
        messages.success(request, gettext("Company settings have been saved."))
        return redirect("company_settings")
    from employees.payroll import PAYE_BANDS
    bands, lower = [], 0
    for upper, rate in PAYE_BANDS:
        bands.append({"lower": lower, "upper": upper, "rate": rate})
        lower = upper
    return render(request, "core/company_settings.html", {"form": form, "company_obj": company, "paye_bands": bands})


@perm_required("core.change_companysettings")
def company_stamp(request):
    return serve_png(CompanySettings.load().stamp)


def forbidden(request, exception=None):
    return render(request, "core/403.html", status=403)


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------
@login_required
def notifications(request):
    from django.utils import timezone

    from .models import Notification
    show = "unread" if request.GET.get("show") == "unread" else "all"
    items = Notification.objects.filter(recipient=request.user).select_related("actor")
    if show == "unread":
        items = items.filter(read_at__isnull=True)
    items = list(items[:200])
    today = timezone.localdate()
    groups = []
    for n in items:
        day = timezone.localtime(n.created_at).date()
        label = gettext("Today") if day == today else gettext("Yesterday") if (today - day).days == 1 else format(local_date(day), "%d %b %Y")
        if not groups or groups[-1]["label"] != label:
            groups.append({"label": label, "items": []})
        groups[-1]["items"].append(n)
    return render(request, "core/notifications.html", {"groups": groups, "show": show, "count": len(items)})


@login_required
def notification_open(request, pk):
    from django.shortcuts import get_object_or_404
    from django.utils import timezone

    from .models import Notification
    n = get_object_or_404(Notification, pk=pk, recipient=request.user)
    if n.read_at is None:
        n.read_at = timezone.now()
        n.save(update_fields=["read_at"])
    return redirect(n.url if n.url.startswith("/") and not n.url.startswith("//") else "notifications")


@login_required
def notifications_read_all(request):
    from django.utils import timezone

    from .models import Notification
    if request.method == "POST":
        Notification.objects.filter(recipient=request.user, read_at__isnull=True).update(read_at=timezone.now())
        messages.success(request, gettext("All notifications marked as read."))
    return redirect("notifications")


@require_POST
@login_required
def session_ping(request):
    """The page calls this while someone is busy on it without changing page (typing, scrolling),
    so the idle sign-out does not end their session. The middleware records the activity."""
    return HttpResponse(status=204)


@require_POST
def set_language(request):
    """Switch between English and Swahili: saved on the profile when signed in, and in a cookie."""
    from django.conf import settings
    from django.utils.http import url_has_allowed_host_and_scheme
    lang = request.POST.get("language", "")
    nxt = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/"
    if not url_has_allowed_host_and_scheme(nxt, {request.get_host()}, require_https=request.is_secure()):
        nxt = "/"
    response = redirect(nxt)
    if lang in dict(settings.LANGUAGES):
        if request.user.is_authenticated and request.user.language != lang:
            request.user.language = lang
            request.user.save(update_fields=["language"])
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, lang, max_age=settings.LANGUAGE_COOKIE_AGE, samesite="Lax")
    return response
