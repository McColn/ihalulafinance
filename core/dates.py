"""
Dates in the page's language inside str.format / f-strings.

    gettext("Starts {0:%d %b %Y}").format(local_date(start))   # "Starts 05 Dec 2026" / "Inaanza 05 Dis 2026"

strftime always writes English month and day names; this wrapper reads the same
%-codes but lets Django write the names, so they follow the active language.
"""
from django.utils import dateformat

CODES = {"d": "d", "b": "M", "B": "F", "Y": "Y", "y": "y", "m": "m", "H": "H", "M": "i", "a": "D", "A": "l", "e": "j"}


class local_date:
    def __init__(self, value):
        self.value = value

    def __format__(self, spec):
        if not spec:
            spec = "%d %b %Y"
        out, i = [], 0
        while i < len(spec):
            c = spec[i]
            if c == "%" and i + 1 < len(spec) and spec[i + 1] in CODES:
                out.append(CODES[spec[i + 1]])
                i += 2
                continue
            out.append("\\" + c if c.isalpha() or c == "\\" else c)
            i += 1
        return dateformat.format(self.value, "".join(out))

    def __str__(self):
        return format(self, "")


def month_label(value, spec="%B %Y"):
    return format(local_date(value), spec)


def month_name(month):
    """Full month name in the active language (calendar.month_name is always English)."""
    from datetime import date
    return format(local_date(date(2000, int(month), 1)), "%B")


def month_abbr(month):
    from datetime import date
    return format(local_date(date(2000, int(month), 1)), "%b")
