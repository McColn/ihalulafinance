from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.exports import table_response
from core.decorators import perm_required
from core.models import CompanySettings

from . import company_report as report
from . import excel, ledger, statements
from .forms import AccountForm, JournalForm, LineFormSet, OpeningForm
from .models import Account, JournalEntry, JournalLine
from django.utils.translation import gettext

REPORTS = "accounting.view_financial_reports"
BOOKS = "accounting.manage_books"
ZERO = Decimal("0.00")


def _day(request, name="as_of", default=None):
    return statements.parse_day(request.GET.get(name), default or timezone.localdate())


def _txns(until):
    return ledger.transactions(until)


# ================================================================ trial balance
@perm_required(REPORTS)
def trial_balance(request):
    as_of = _day(request)
    tb = statements.trial_balance(as_of, _txns(as_of))
    if request.GET.get("export") == "xlsx":
        return excel.trial_balance(tb, CompanySettings.load())
    return render(request, "accounting/trial_balance.html", {"tb": tb, "as_of": as_of, "today": timezone.localdate()})


# ================================================================ balance sheet
@perm_required(REPORTS)
def balance_sheet(request):
    as_of = _day(request)
    compare_on = statements.parse_day(request.GET.get("compare"), date(as_of.year - 1, 12, 31))
    txns = _txns(max(as_of, compare_on))
    bs = statements.balance_sheet(as_of, txns)
    cmp = statements.balance_sheet(compare_on, txns) if request.GET.get("compare") != "none" else None
    if request.GET.get("export") == "xlsx":
        return excel.balance_sheet(bs, cmp, CompanySettings.load())
    return render(request, "accounting/balance_sheet.html", {
        "bs": bs, "cmp": cmp, "as_of": as_of, "compare_on": compare_on,
        "cmp_map": _amount_map(cmp), "has_opening": JournalEntry.objects.filter(kind="opening").exists()})


def _amount_map(stmt):
    """{account pk: amount} of a balance sheet, for the comparison column."""
    if not stmt:
        return {}
    out = {}
    for group in ("assets", "liabilities"):
        for sec in stmt[group]:
            out[f"s:{sec['key']}"] = sec["total"]
            for r in sec["rows"]:
                out[r["account"].pk] = r["amount"]
    for r in stmt["equity_rows"]:
        out[r["account"].pk if r["account"] else "profit"] = r["amount"]
    return out


# ================================================================ income statement
def _period(request):
    key, start, end, label = report.period(request.GET)
    return key, start, end, label


def _year_before(day):
    return day.replace(year=day.year - 1) if not (day.month == 2 and day.day == 29) else date(day.year - 1, 2, 28)


@perm_required(REPORTS)
def income_statement(request):
    key, start, end, label = _period(request)
    prev_start, prev_end = _year_before(start), _year_before(end)
    txns = _txns(end)
    pl = statements.income_statement(start, end, txns)
    cmp = statements.income_statement(prev_start, prev_end, txns)
    if request.GET.get("export") == "xlsx":
        return excel.income_statement(pl, cmp, CompanySettings.load())
    prev = {}
    for group in ("income", "expenses"):
        for sec in cmp[group]:
            prev[f"s:{sec['key']}"] = sec["total"]
            for r in sec["rows"]:
                prev[r["account"].pk] = r["amount"]
    return render(request, "accounting/income_statement.html", {
        "pl": pl, "cmp": cmp, "prev": prev, "period_key": key, "label": label, "presets": report.PRESETS,
        "start": start, "end": end})


# ================================================================ chart of accounts & ledger
@perm_required(REPORTS)
def account_list(request):
    as_of = _day(request)
    bal = statements.account_balances(as_of, _txns(as_of))
    accounts = list(Account.objects.annotate(n=Count("lines")))
    groups = []
    for value, label in Account.Type.choices:
        rows = [{"account": a, "balance": bal.get(a.pk, ZERO)} for a in accounts if a.type == value]
        groups.append({"type": value, "label": label, "rows": rows, "tone": Account.TONES[value],
                       "total": sum((r["balance"] for r in rows), ZERO)})
    if request.GET.get("export") == "xlsx":
        return table_response(CompanySettings.load(), gettext("Chart of accounts"), [
            (gettext("Code"), 10), (gettext("Account"), 44), (gettext("Type"), 16), (gettext("Balance"), 20)],
            [(r["account"].code, r["account"].name, str(g["label"]), r["balance"]) for g in groups for r in g["rows"]],
            f"accounts-{as_of:%Y-%m-%d}")
    form = None
    if request.user.has_perm(BOOKS):
        edit = request.GET.get("edit", "")
        instance = get_object_or_404(Account, pk=edit) if edit.isdigit() else None
        form = AccountForm(request.POST or None, instance=instance)
        if request.method == "POST" and form.is_valid():
            account = form.save()
            messages.success(request, gettext("Saved {0}.").format(account))
            return redirect("account_list")
    return render(request, "accounting/accounts.html", {
        "groups": groups, "as_of": as_of, "form": form, "editing": form.instance if form and form.instance.pk else None,
        "open_form": bool(form and (form.is_bound or form.instance.pk)), "sections": Account.SECTIONS_OF})


@require_POST
@perm_required(BOOKS)
def account_delete(request, pk):
    account = get_object_or_404(Account, pk=pk)
    if account.is_system or account.lines.exists():
        messages.error(request, gettext("{0} is used by the system or by journal entries; switch it off instead.").format(account))
    else:
        account.delete()
        messages.success(request, gettext("Deleted {0}.").format(account))
    return redirect("account_list")


@perm_required(REPORTS)
def account_ledger(request, pk):
    account = get_object_or_404(Account, pk=pk)
    today = timezone.localdate()
    start = _day(request, "from", date(today.year, 1, 1))
    end = _day(request, "to", today)
    if end < start:
        start, end = end, start
    led = statements.account_ledger(account, start, end, _txns(end))
    if request.GET.get("export") == "xlsx":
        return excel.ledger(led, CompanySettings.load())
    return render(request, "accounting/ledger.html", {
        "led": led, "account": account, "start": start, "end": end,
        "accounts": Account.objects.filter(is_active=True), "kinds": ledger.SOURCE_KINDS})


# ================================================================ journal entries
@perm_required(REPORTS)
def journal_list(request):
    entries = (JournalEntry.objects.select_related("created_by")
               .prefetch_related(Prefetch("lines", queryset=JournalLine.objects.select_related("account"))))
    kind = request.GET.get("kind", "")
    if kind in JournalEntry.Kind.values:
        entries = entries.filter(kind=kind)
    if request.GET.get("export") == "xlsx":
        rows = [(e.number, e.date, e.description, l.account.code, l.account.name, l.debit or None, l.credit or None)
                for e in entries for l in e.lines.all()]
        return table_response(CompanySettings.load(), gettext("Journal"), [
            (gettext("Number"), 14), (gettext("Date"), 13), (gettext("Description"), 36), (gettext("Code"), 9),
            (gettext("Account"), 28), (gettext("Debit"), 16), (gettext("Credit"), 16)], rows, "journal")
    return render(request, "accounting/journal_list.html", {
        "entries": entries[:200], "kind": kind, "kinds": JournalEntry.Kind.choices,
        "can_write": request.user.has_perm(BOOKS)})


@perm_required(BOOKS)
def journal_new(request):
    form = JournalForm(request.POST or None, initial={"date": timezone.localdate()})
    lines = LineFormSet(request.POST or None, queryset=JournalLine.objects.none(), prefix="lines")
    if request.method == "POST" and form.is_valid() and lines.is_valid():
        with transaction.atomic():
            entry = form.save(commit=False)
            entry.created_by = request.user
            entry.save()
            for f in lines.forms:
                if not f.is_blank:
                    line = f.save(commit=False)
                    line.entry = entry
                    line.save()
        messages.success(request, gettext("{0} saved: {1:,.2f} debited and credited.").format(entry.number, entry.total))
        return redirect(entry)
    return render(request, "accounting/journal_form.html", {"form": form, "lines": lines})


@perm_required(REPORTS)
def journal_detail(request, pk):
    entry = get_object_or_404(JournalEntry.objects.select_related("created_by", "reverses"), pk=pk)
    lines = list(entry.lines.select_related("account"))
    return render(request, "accounting/journal_detail.html", {
        "entry": entry, "lines": lines, "debit": sum((l.debit for l in lines), ZERO),
        "credit": sum((l.credit for l in lines), ZERO), "can_write": request.user.has_perm(BOOKS),
        "reversals": entry.reversals.all()})


@require_POST
@perm_required(BOOKS)
def journal_reverse(request, pk):
    entry = get_object_or_404(JournalEntry, pk=pk)
    if entry.reversals.exists():
        messages.error(request, gettext("{0} has already been reversed.").format(entry.number))
        return redirect(entry)
    day = statements.parse_day(request.POST.get("date"), timezone.localdate())
    with transaction.atomic():
        rev = JournalEntry.objects.create(date=day, kind=JournalEntry.Kind.REVERSAL, reverses=entry,
                                          description=f"Reversal of {entry.number}: {entry.description}"[:200],
                                          reference=entry.reference, created_by=request.user)
        for l in entry.lines.all():
            JournalLine.objects.create(entry=rev, account=l.account, debit=l.credit, credit=l.debit, memo=l.memo)
    messages.success(request, gettext("{0} reversed by {1}.").format(entry.number, rev.number))
    return redirect(rev)


@require_POST
@perm_required(BOOKS)
def journal_delete(request, pk):
    entry = get_object_or_404(JournalEntry, pk=pk)
    number = entry.number
    entry.delete()
    messages.success(request, gettext("{0} deleted.").format(number))
    return redirect("journal_list")


@perm_required(BOOKS)
def opening_balances(request):
    entry = JournalEntry.objects.filter(kind=JournalEntry.Kind.OPENING).first()
    accounts = list(Account.objects.filter(type__in=["asset", "liability", "equity"], is_active=True))
    initial_lines = {}
    if entry:
        for l in entry.lines.all():
            initial_lines[l.account_id] = (l.debit, l.credit)
    first_record = _first_record_day()
    form = OpeningForm(request.POST or None, accounts=accounts, initial_lines=initial_lines,
                       initial={"date": entry.date if entry else (first_record - timedelta(days=1))})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        balancing = Account.objects.get(key="opening_equity")
        debit = sum((x[1] for x in d["lines"]), ZERO)
        credit = sum((x[2] for x in d["lines"]), ZERO)
        with transaction.atomic():
            if entry:
                entry.lines.all().delete()
                entry.date = d["date"]
                entry.save(update_fields=["date"])
            else:
                entry = JournalEntry.objects.create(date=d["date"], kind=JournalEntry.Kind.OPENING,
                                                    description="Opening balances", created_by=request.user)
            for account, dr, cr in d["lines"]:
                JournalLine.objects.create(entry=entry, account=account, debit=dr, credit=cr)
            if debit != credit:
                JournalLine.objects.create(entry=entry, account=balancing, debit=max(ZERO, credit - debit),
                                           credit=max(ZERO, debit - credit), memo="Balancing figure")
        messages.success(request, f"Opening balances on {entry.date:%d %b %Y} saved"
                                  + (f"; {abs(debit - credit):,.2f} put to opening balance equity to balance them."
                                     if debit != credit else "."))
        return redirect("balance_sheet")
    return render(request, "accounting/opening_balances.html", {
        "form": form, "entry": entry, "first_record": first_record})


def _first_record_day():
    from finance.models import Expense, Income
    days = [d for d in (Income.objects.order_by("date").values_list("date", flat=True).first(),
                        Expense.objects.order_by("date").values_list("date", flat=True).first()) if d]
    return min(days) if days else timezone.localdate()


# ================================================================ company report
@perm_required("accounting.view_company_report")
def company_report_view(request):
    key, start, end, label = report.period(request.GET)
    data = report.build(start, end)
    if request.GET.get("export") == "xlsx":
        return excel.company_report(data, start, end, label, CompanySettings.load())
    return render(request, "accounting/company_report.html", {
        "r": data, "period_key": key, "start": start, "end": end, "label": label, "presets": report.PRESETS,
        "can_books": request.user.has_perm(REPORTS)})
