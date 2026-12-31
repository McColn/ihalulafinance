"""
Double entry from the records the system already keeps.

Every source record becomes one Transaction whose debits equal its credits:

  money in (Income)        Dr cash / bank / mobile money       Cr revenue, loan, capital or disposals
  expense (Expense)        Dr the expense account               Cr the account it was paid from
  asset bought & paid      Dr property & equipment              Cr bank           (the purchase expense is not
                                                                                   counted again as an expense)
  asset entered at cost    Dr property & equipment              Cr opening balance equity
  depreciation (per year)  Dr depreciation expense              Cr accumulated depreciation
  asset disposed of        Dr accumulated depreciation + Dr disposals (book value)   Cr property & equipment
  journal entry            as written (it is checked to balance when saved)

Because each transaction balances, the trial balance always balances: total debits equal
total credits, and on the balance sheet assets equal liabilities plus equity.
The books follow the cash basis for what the system records by itself; money owed and
other accruals are added with journal entries.
"""
from collections import namedtuple
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Prefetch

from .models import Account, JournalEntry, JournalLine
from django.utils.translation import gettext, gettext_lazy

ZERO = Decimal("0.00")
CENT = Decimal("0.01")

Line = namedtuple("Line", "account debit credit memo")


class Transaction:
    __slots__ = ("date", "description", "reference", "kind", "url", "lines", "source")

    def __init__(self, day, description, kind, url="", reference="", source=""):
        self.date, self.description, self.kind, self.url = day, description, kind, url
        self.reference, self.lines, self.source = reference, [], source

    def dr(self, account, amount, memo=""):
        if amount:
            self.lines.append(Line(account, Decimal(amount).quantize(CENT), ZERO, memo))
        return self

    def cr(self, account, amount, memo=""):
        if amount:
            self.lines.append(Line(account, ZERO, Decimal(amount).quantize(CENT), memo))
        return self

    @property
    def total(self):
        return sum((l.debit for l in self.lines), ZERO)

    @property
    def balanced(self):
        return sum((l.debit for l in self.lines), ZERO) == sum((l.credit for l in self.lines), ZERO)


# What each record posts to (Account.key). The accounts are made by migration 0002.
INCOME_ACCOUNTS = {
    "sales": "sales", "fees": "fees", "contract": "contract", "grant": "grants", "interest": "interest",
    "refund": "other_income", "other_income": "other_income", "asset_sale": "disposals", "loan": "loans",
    "capital": "capital",
}
EXPENSE_ACCOUNTS = {
    "supplies": "supplies", "services": "services", "travel": "travel", "utilities": "utilities",
    "equipment": "equipment_expense", "maintenance": "maintenance", "other": "other_expense",
    # payroll-type categories paid outside a payroll (e.g. a tax paid by payment request)
    "salaries": "salaries", "paye": "taxes", "nssf": "taxes", "nhif": "taxes", "heslb": "taxes", "sdl": "taxes",
    "wcf": "taxes", "deduction": "taxes",
}
METHOD_ACCOUNTS = {"bank": "bank", "cheque": "bank", "mobile": "mobile", "lipa": "mobile", "cash": "cash"}
SOURCE_KINDS = {
    "income": gettext_lazy("Money in"), "expense": gettext_lazy("Expense"), "payroll": gettext_lazy("Payroll"), "request": gettext_lazy("Payment request"),
    "asset": gettext_lazy("Asset"), "depreciation": gettext_lazy("Depreciation"), "disposal": gettext_lazy("Asset disposal"), "journal": gettext_lazy("Journal entry"),
}


class MissingAccounts(Exception):
    pass


def system_accounts():
    accounts = {a.key: a for a in Account.objects.exclude(key__isnull=True)}
    needed = set(INCOME_ACCOUNTS.values()) | set(EXPENSE_ACCOUNTS.values()) | set(METHOD_ACCOUNTS.values()) | {
        "ppe", "acc_dep", "depreciation", "opening_equity", "retained", "employer_contributions"}
    missing = needed - set(accounts)
    if missing:
        raise MissingAccounts(gettext("These system accounts are missing: {0}. Run migrate.").format(', '.join(sorted(missing))))
    return accounts


def _url(name, *args):
    from django.urls import reverse
    try:
        return reverse(name, args=args)
    except Exception:
        return ""


# ------------------------------------------------------------------ the sources
def _money_in(acc, until):
    from finance.models import Income
    for i in Income.objects.filter(date__lte=until):
        t = Transaction(i.date, i.title, "income", _url("income_edit", i.pk), i.reference, i.received_from)
        t.dr(acc[METHOD_ACCOUNTS.get(i.method, "bank")], i.amount, i.get_method_display())
        t.cr(acc[INCOME_ACCOUNTS.get(i.category, "other_income")], i.amount, i.get_category_display())
        yield t


def _expenses(acc, until, capitalised):
    from finance.models import Collection, Expense
    qs = Expense.objects.filter(date__lte=until).select_related("payment_request", "payroll")
    # Snippe keeps its fee from the mobile money it collected.
    collected = set(Collection.objects.filter(fee_expense__isnull=False).values_list("fee_expense_id", flat=True))
    for e in qs:
        if e.pk in capitalised:
            continue  # posted as the asset itself
        if e.payroll_id:
            debit = acc["employer_contributions"] if e.source == "employer" else acc["salaries"]
            kind, url, paid_from = "payroll", _url("payroll_detail", e.payroll_id), acc["bank"]
        elif e.payment_request_id:
            debit = acc[EXPENSE_ACCOUNTS.get(e.category, "other_expense")]
            req = e.payment_request
            kind, url = "request", _url("request_detail", req.pk)
            paid_from = acc[METHOD_ACCOUNTS.get(req.payment_method or "bank", "bank")]
        else:
            debit = acc[EXPENSE_ACCOUNTS.get(e.category, "other_expense")]
            kind, url, paid_from = "expense", "", acc["mobile" if e.pk in collected else "bank"]
        t = Transaction(e.date, e.title, kind, url, source=e.payee)
        t.dr(debit, e.amount, e.get_category_display()).cr(paid_from, e.amount, e.payee)
        yield t


def _accumulated(asset, on):
    """Depreciation from purchase up to `on` (0 before it was bought)."""
    if not asset.depreciates() or on < asset.purchase_date:
        return ZERO
    return (asset.purchase_cost - asset.calculated_value(on=on)).quantize(CENT)


def _assets(acc, until):
    from assets.models import Asset
    capitalised = set()
    txns = []
    for a in Asset.objects.filter(purchase_cost__gt=0).select_related("purchase_expense", "category"):
        bought = a.purchase_date or a.created_at.date()
        if a.purchase_expense_id:
            capitalised.add(a.purchase_expense_id)
            bought = a.purchase_expense.date
        if bought > until:
            continue
        url = _url("asset_detail", a.pk)
        t = Transaction(bought, f"{a.tag} · {a.name}", "asset", url, a.invoice_number, a.supplier)
        t.dr(acc["ppe"], a.purchase_cost, a.category.name)
        if a.purchase_expense_id:
            t.cr(acc["bank"], a.purchase_cost, gettext("Purchase paid"))
        else:
            t.cr(acc["opening_equity"], a.purchase_cost, gettext("Entered in the asset register at cost"))
        txns.append(t)

        disposed = a.status == Asset.Status.DISPOSED and a.disposed_on and a.disposed_on <= until
        end = min(until, a.disposed_on) if disposed else until
        if a.depreciates():
            done = ZERO
            for year in range(a.purchase_date.year, end.year + 1):
                day = min(date(year, 12, 31), end)
                total = _accumulated(a, day)
                amount = total - done
                if amount > 0:
                    txns.append(Transaction(day, gettext("Depreciation {0} · {1} {2}").format(year, a.tag, a.name), "depreciation", url)
                                .dr(acc["depreciation"], amount, a.get_depreciation_display())
                                .cr(acc["acc_dep"], amount, a.tag))
                done = total
        if disposed:
            dep = _accumulated(a, a.disposed_on) if a.depreciates() else ZERO
            t = Transaction(a.disposed_on, gettext("Disposal of {0} · {1}").format(a.tag, a.name), "disposal", url,
                            source=a.get_disposal_method_display())
            t.dr(acc["acc_dep"], dep, gettext("Depreciation written back"))
            t.dr(acc["disposals"], a.purchase_cost - dep, gettext("Book value disposed of"))
            t.cr(acc["ppe"], a.purchase_cost, gettext("Cost removed"))
            txns.append(t)
    return txns, capitalised


def _journals(until):
    lines = Prefetch("lines", queryset=JournalLine.objects.select_related("account"))
    for j in JournalEntry.objects.filter(date__lte=until).prefetch_related(lines):
        t = Transaction(j.date, j.description, "journal", j.get_absolute_url(), j.reference or j.number,
                        j.get_kind_display())
        for l in j.lines.all():
            t.lines.append(Line(l.account, l.debit, l.credit, l.memo))
        yield t


def transactions(until=None):
    """Every transaction dated up to `until` (default: far future), oldest first."""
    until = until or date(2100, 12, 31)
    acc = system_accounts()
    asset_txns, capitalised = _assets(acc, until)
    txns = [*_money_in(acc, until), *_expenses(acc, until, capitalised), *asset_txns, *_journals(until)]
    txns.sort(key=lambda t: (t.date, t.kind))
    return txns


# ------------------------------------------------------------------ balances
def balances(txns, start=None, end=None):
    """{account: (debit, credit)} for transactions with start <= date <= end."""
    out = {}
    for t in txns:
        if (start and t.date < start) or (end and t.date > end):
            continue
        for l in t.lines:
            d, c = out.get(l.account, (ZERO, ZERO))
            out[l.account] = (d + l.debit, c + l.credit)
    return out


def year_start(day):
    return date(day.year, 1, 1)


def previous_day(day):
    return day - timedelta(days=1)
