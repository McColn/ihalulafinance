"""
Financial statements from the ledger. The financial year is the calendar year: income and
expenses of earlier years are closed into retained earnings, so the trial balance of any
date shows this year's income and expenses next to every balance sheet account.
"""
from datetime import date, timedelta
from decimal import Decimal

from .ledger import ZERO, balances, transactions, year_start
from .models import Account
from django.utils.translation import gettext

SECTION_LABELS = dict(Account.Section.choices)


def _net(account, debit, credit):
    """The balance in the account's normal direction (debit for assets and expenses)."""
    return debit - credit if account.debit_normal else credit - debit


def _closing(txns, as_of):
    """{account: (debit, credit)} as of a date, with earlier years' profit moved to retained earnings."""
    fy = year_start(as_of)
    acc = Account.objects.get(key="retained")
    cumulative = balances(txns, end=as_of)
    this_year = balances(txns, start=fy, end=as_of)
    out, prior_profit = {}, ZERO
    for account, (d, c) in cumulative.items():
        if account.is_balance_sheet:
            out[account] = (d, c)
        else:
            yd, yc = this_year.get(account, (ZERO, ZERO))
            out[account] = (yd, yc)
            prior_profit += (c - yc) - (d - yd)
    if prior_profit:
        d, c = out.get(acc, (ZERO, ZERO))
        out[acc] = (d, c + prior_profit) if prior_profit > 0 else (d - prior_profit, c)
    return out, prior_profit


def trial_balance(as_of, txns=None):
    txns = txns if txns is not None else transactions(as_of)
    closing, prior_profit = _closing(txns, as_of)
    rows, total_dr, total_cr = [], ZERO, ZERO
    for account in sorted(closing, key=lambda a: a.code):
        d, c = closing[account]
        net = d - c
        if not net and not (d or c):
            continue
        row = {"account": account, "debit": net if net > 0 else ZERO, "credit": -net if net < 0 else ZERO,
               "moved_dr": d, "moved_cr": c}
        if not net:
            row["zero"] = True
        rows.append(row)
        total_dr += row["debit"]
        total_cr += row["credit"]
    groups = []
    for value, label in Account.Type.choices:
        items = [r for r in rows if r["account"].type == value]
        if items:
            groups.append({"type": value, "label": label, "rows": items,
                           "debit": sum((r["debit"] for r in items), ZERO),
                           "credit": sum((r["credit"] for r in items), ZERO)})
    return {"as_of": as_of, "year_start": year_start(as_of), "groups": groups, "debit": total_dr,
            "credit": total_cr, "difference": total_dr - total_cr, "balanced": total_dr == total_cr,
            "prior_profit": prior_profit, "count": len(rows)}


def _section_rows(closing, type_, sections):
    out = []
    for section in sections:
        items = []
        for account in sorted(closing, key=lambda a: a.code):
            if account.type != type_ or account.section != section:
                continue
            d, c = closing[account]
            amount = _net(account, d, c) if type_ != "asset" else d - c
            if amount:
                items.append({"account": account, "amount": amount})
        if items:
            out.append({"key": section, "label": SECTION_LABELS[section], "rows": items,
                        "total": sum((r["amount"] for r in items), ZERO)})
    return out


def balance_sheet(as_of, txns=None):
    txns = txns if txns is not None else transactions(as_of)
    closing, _ = _closing(txns, as_of)
    profit = income_statement(year_start(as_of), as_of, txns)["net"]
    assets = _section_rows(closing, "asset", Account.SECTIONS_OF["asset"])
    liabilities = _section_rows(closing, "liability", Account.SECTIONS_OF["liability"])
    equity = _section_rows(closing, "equity", ["equity"])
    equity_rows = equity[0]["rows"] if equity else []
    if profit:
        equity_rows.append({"account": None, "label": gettext("Profit for {0} to date").format(as_of.year) if profit > 0
                            else gettext("Loss for {0} to date").format(as_of.year), "amount": profit})
    equity_total = sum((r["amount"] for r in equity_rows), ZERO)
    total_assets = sum((s["total"] for s in assets), ZERO)
    total_liabilities = sum((s["total"] for s in liabilities), ZERO)
    cash = sum((closing.get(a, (ZERO, ZERO))[0] - closing.get(a, (ZERO, ZERO))[1]
                for a in closing if a.key in ("cash", "bank", "mobile")), ZERO)
    return {
        "as_of": as_of, "assets": assets, "liabilities": liabilities, "equity_rows": equity_rows,
        "total_assets": total_assets, "total_liabilities": total_liabilities, "total_equity": equity_total,
        "total_claims": total_liabilities + equity_total, "difference": total_assets - total_liabilities - equity_total,
        "balanced": total_assets == total_liabilities + equity_total, "profit": profit, "cash": cash,
        "negative_cash": [{"account": a, "amount": closing[a][0] - closing[a][1]} for a in sorted(closing, key=lambda a: a.code)
                          if a.key in ("cash", "bank", "mobile") and closing[a][0] - closing[a][1] < 0],
    }


def income_statement(start, end, txns=None):
    txns = txns if txns is not None else transactions(end)
    moved = balances(txns, start=start, end=end)
    income = _section_rows(moved, "income", Account.SECTIONS_OF["income"])
    expenses = _section_rows(moved, "expense", Account.SECTIONS_OF["expense"])
    total_income = sum((s["total"] for s in income), ZERO)
    total_expenses = sum((s["total"] for s in expenses), ZERO)
    revenue = next((s["total"] for s in income if s["key"] == "operating_income"), ZERO)
    return {"start": start, "end": end, "income": income, "expenses": expenses, "total_income": total_income,
            "total_expenses": total_expenses, "net": total_income - total_expenses, "revenue": revenue,
            "margin": round(float((total_income - total_expenses) / total_income * 100), 1) if total_income else None}


def account_ledger(account, start, end, txns=None):
    """One account's postings between two dates, with the balance brought forward and a running balance."""
    txns = txns if txns is not None else transactions(end)
    opening = ZERO
    if account.is_balance_sheet:
        before = balances(txns, end=start - timedelta(days=1)).get(account, (ZERO, ZERO))
        opening = _net(account, *before)
    else:
        fy = year_start(start)
        if fy < start:
            before = balances(txns, start=fy, end=start - timedelta(days=1)).get(account, (ZERO, ZERO))
            opening = _net(account, *before)
    rows, running, total_dr, total_cr = [], opening, ZERO, ZERO
    for t in txns:
        if t.date < start or t.date > end:
            continue
        for l in t.lines:
            if l.account.pk != account.pk:
                continue
            running += (l.debit - l.credit) if account.debit_normal else (l.credit - l.debit)
            total_dr += l.debit
            total_cr += l.credit
            others = sorted({x.account.name for x in t.lines if x.account.pk != account.pk})
            rows.append({"t": t, "line": l, "balance": running, "against": ", ".join(others)})
    return {"account": account, "start": start, "end": end, "opening": opening, "rows": rows, "debit": total_dr,
            "credit": total_cr, "closing": running}


def account_balances(as_of, txns=None):
    """{account_pk: balance in its normal direction} for the chart of accounts page."""
    txns = txns if txns is not None else transactions(as_of)
    closing, _ = _closing(txns, as_of)
    return {a.pk: _net(a, d, c) for a, (d, c) in closing.items()}


def parse_day(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


def sub(a, b):
    return (a or Decimal(0)) - (b or Decimal(0))
