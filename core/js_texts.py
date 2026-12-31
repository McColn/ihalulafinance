"""
Texts that app.js writes into the page, translated on the server.

base.html puts them in the page as JSON ({% js_texts %}); app.js looks them up
with T("English text", {name: value}). {name} parts are filled in by app.js.
The English text is the key, so add any new JS text here too.
"""
from django.utils.translation import gettext, gettext_noop as _

TEXTS = [
    _("Other deduction"),
    _("Hide password"),
    _("Show password"),
    _("Are you sure?"),
    _("Delete"),
    _("Yes"),
    _("No"),
    _("Account number"),
    _("e.g. M-Pesa"),
    _("e.g. CRDB Bank"),
    _("Show less"),
    # Leave request hint
    _("1 day"),
    _("{n} days"),
    _("{days} (working days)"),
    _("{days} (working days, {skipped} weekend/holiday left out)"),
    _("{days} (calendar days)"),
    _("only {days} left — your approver may count the rest against another type"),
    _("{days} left after this"),
    _("The last day is before the first day."),
    _("{days} left"),
    _("No yearly limit"),
    _("apply {days} ahead"),
    _("a signed {doc} is needed — download the form after applying"),
    # Journal entry / opening balances
    _("Enter the balances."),
    _("Enter the amounts: debits and credits must be equal."),
    _("Balanced: {amount} debited and credited."),
    _("{amount} will be credited to opening balance equity to balance it."),
    _("{amount} will be debited to opening balance equity to balance it."),
    _("Not balanced: credits are short by {amount}."),
    _("Not balanced: debits are short by {amount}."),
    # Payment request budget hint
    _(" · this amount is {amount} more than is left"),
    _(" · {amount} left after this request"),
]


def catalog():
    """{English: current language} for the texts above."""
    return {t: gettext(t) for t in TEXTS}
