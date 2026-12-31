"""
A language-aware |pluralize, loaded for every template (TEMPLATES "builtins").

English keeps Django's behaviour (item → items). Kiswahili marks the plural at
the front of the word (kipengele → vipengele), and the translations are already
written in a form that reads for any number, so the English endings are left out.
"""
from django import template
from django.template.defaultfilters import pluralize as english_pluralize
from django.utils.translation import get_language

register = template.Library()

# English argument -> (one, many) in Kiswahili; anything else adds nothing.
SWAHILI = {"person,people": ("mtu", "watu")}


@register.filter(is_safe=False)
def pluralize(value, arg="s"):
    if (get_language() or "en").startswith("en"):
        return english_pluralize(value, arg)
    words = SWAHILI.get(arg)
    if not words:
        return ""
    return words[1] if english_pluralize(value, "x,y") == "y" else words[0]
