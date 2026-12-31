from django.conf import settings
from . import tokens
from .models import CompanySettings
from .navigation import build_menu


def panel(request):
    company = CompanySettings.load()
    context = {"company": company, "company_name": company.name, "payment_codes": settings.PAYMENT_OTP,
               "codes_by": tokens.channels_label()}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from .notify import unread_count
        from .middleware import idle_seconds
        context["idle_seconds"] = idle_seconds()
        context["nav_menu"] = build_menu(request)
        context["unread_notifications"] = unread_count(user)
        real_pk = request.session.get("impersonator_id")
        if real_pk:
            from employees.models import Employee
            context["impersonator"] = Employee.objects.filter(pk=real_pk).first()
    return context
