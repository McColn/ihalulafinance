from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def qs(context, **changes):
    """The current query string with some values replaced: {% qs page=2 %}.
    A value of None or "" removes the parameter."""
    params = context["request"].GET.copy()
    params.pop("partial", None)
    for key, value in changes.items():
        if value in (None, ""):
            params.pop(key, None)
        else:
            params[key] = value
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.filter
def opened_by(employee, user):
    """{% if person|opened_by:request.user %}: may they open this person's profile?"""
    from employees.scope import can_open
    return bool(employee) and can_open(user, employee)


@register.filter
def field_type(bound_field):
    """Widget kind for styling: input, select, textarea, checkbox, file."""
    widget = bound_field.field.widget
    name = widget.__class__.__name__.lower()
    if "checkbox" in name and "multiple" not in name:
        return "checkbox"
    if "select" in name:
        return "select"
    if "textarea" in name:
        return "textarea"
    if "file" in name:
        return "file"
    return "input"


AVATAR_TONES = ["indigo", "teal", "rose", "amber", "violet", "blue", "green", "orange"]


@register.filter
def tone(pk):
    """A stable colour for an avatar without a photo."""
    try:
        return AVATAR_TONES[int(pk) % len(AVATAR_TONES)]
    except (TypeError, ValueError):
        return "slate"


@register.filter
def ago(value):
    """A short, single-unit age: "3 days ago", "7 months ago", "2 years ago"."""
    from datetime import date

    if not value:
        return ""
    days = (date.today() - value).days
    from django.utils.translation import gettext
    if days < 0:
        return gettext("upcoming")
    if days == 0:
        return gettext("today")
    units = ((365, gettext("1 year ago"), gettext("{n} years ago")), (30, gettext("1 month ago"), gettext("{n} months ago")),
             (7, gettext("1 week ago"), gettext("{n} weeks ago")), (1, gettext("1 day ago"), gettext("{n} days ago")))
    for size, one, many in units:
        if days >= size:
            n = days // size
            return one if n == 1 else many.replace("{n}", str(n))
    return ""


@register.filter
def phone(value):
    """"+255712345678" -> "+255 712 345 678" for display."""
    if not value or not value.startswith("+") or len(value) < 11:
        return value or ""
    digits = value[1:]
    cc_len = len(digits) - 9 if len(digits) > 9 else 0
    local = digits[cc_len:]
    return f"+{digits[:cc_len]} {local[:3]} {local[3:6]} {local[6:]}".strip()


@register.filter
def cut_first(value):
    """Keep only the first part of a timesince string: "2 days, 3 hours" -> "2 days"."""
    return str(value).split(",")[0].strip()


@register.filter
def money(value):
    """1250000 -> "1,250,000"; 1250.5 -> "1,250.50". Empty for None."""
    from decimal import Decimal, InvalidOperation

    if value is None or value == "":
        return ""
    try:
        value = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return value
    text = f"{abs(value):,.2f}"
    if text.endswith(".00"):
        text = text[:-3]
    return ("-" if value < 0 else "") + text


@register.filter
def money_dash(value):
    """Like money, but "—" for zero or empty."""
    try:
        if value is None or value == "" or float(value) == 0:
            return "—"
    except (TypeError, ValueError):
        return value
    return money(value)


@register.filter
def acct(value):
    """Accounting style: 1,250,000.00; negatives in brackets (1,250,000.00); "—" for zero."""
    from decimal import Decimal, InvalidOperation

    if value is None or value == "":
        return "—"
    try:
        value = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return value
    if value == 0:
        return "—"
    text = f"{abs(value):,.2f}"
    return f"({text})" if value < 0 else text


@register.filter
def jsonify(value):
    """A value as JSON for a data-* attribute (Django's autoescaping makes it attribute-safe)."""
    import json

    return json.dumps(value)


@register.filter
def can_manage(user, employee):
    """Superuser accounts can only be managed by superusers."""
    return bool(user.is_superuser or not employee.is_superuser)


@register.simple_tag
def asset(path):
    """Static URL with ?v=<last change> so browsers fetch a fresh copy after every edit."""
    import os

    from django.contrib.staticfiles import finders
    from django.templatetags.static import static
    url = static(path)
    found = finders.find(path)
    if found:
        url += f"?v={int(os.path.getmtime(found))}"
    return url


@register.simple_tag
def pay_suggestions():
    """Bank and mobile money names offered as suggestions in payment account fields."""
    from employees.models import BANKS, MOBILE_NETWORKS
    return {"banks": BANKS, "networks": MOBILE_NETWORKS}


@register.filter
def masked(value, keep=4):
    """"0152034567800" -> "•••• 7800": enough to recognise an account without showing it all."""
    value = "".join(str(value or "").split())
    if not value:
        return ""
    return value if len(value) <= keep else f"•••• {value[-int(keep):]}"


@register.filter
def get_item(mapping, key):
    """mapping|get_item:key -> mapping[key], or None."""
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.simple_tag
def js_texts():
    """The texts app.js writes, in the current language (read by T() in app.js)."""
    from django.utils.html import json_script
    from core.js_texts import catalog
    return json_script(catalog(), "js-texts")
