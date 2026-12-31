"""Excel downloads of the budget tracking and of the fund changes."""
from openpyxl import Workbook

from accounting.excel import Sheet, respond


def overview(period, groups, totals, company):
    wb = Workbook()
    ws = wb.active
    ws.title = "Budget"
    s = Sheet(ws, company, f"Budget tracking · {period.name}",
              f"{period.start_date:%d %b %Y} to {period.end_date:%d %b %Y} · {company.currency}",
              [34, 20, 18, 16, 18, 18, 18, 18, 18, 10])
    s.header("Budget item", "Kind", "Planned", "Added", "Budget", "Used (paid)", "Reserved (open)",
             "Left to request", "Difference (budget − used)", "Used %")
    for g in groups:
        s.section(g["department"].name)
        for l in g["lines"]:
            s.row(l.name, l.category_label, l.planned, l.added_amount, l.total, l.used_amount, l.reserved_amount,
                  l.available, l.balance, f"{l.used_pct}%", money_from=3)
        t = g["totals"]
        s.row(f"Total {g['department'].name}", "", t["planned"], t["added_amount"], t["total"], t["used_amount"],
              t["reserved_amount"], t["available"], t["balance"], f"{t['used_pct']}%", bold=True, money_from=3)
    s.blank()
    s.row("Company total", "", totals["planned"], totals["added_amount"], totals["total"], totals["used_amount"],
          totals["reserved_amount"], totals["available"], totals["balance"], f"{totals['used_pct']}%",
          total=True, money_from=3)
    return respond(wb, f"budget-{period.name.replace('/', '-').replace(' ', '-').lower()}.xlsx")


def adjustments(period, rows, added, reduced, company):
    wb = Workbook()
    ws = wb.active
    ws.title = "Fund changes"
    s = Sheet(ws, company, f"Budget fund changes · {period.name}", f"Additions and reductions · {company.currency}",
              [18, 22, 30, 18, 50, 24])
    s.header("Date", "Department", "Budget item", "Amount", "Reason", "By")
    for r in rows:
        s.row(f"{r.created_at:%d %b %Y %H:%M}", r.line.department.name, r.line.name, r.amount, r.reason,
              r.created_by.full_name if r.created_by else "", money_from=4)
    s.blank()
    s.row("", "", "Added", added, money_from=4, bold=True)
    s.row("", "", "Reduced", -reduced, money_from=4, bold=True)
    s.row("", "", "Net change", added - reduced, money_from=4, total=True)
    return respond(wb, f"budget-changes-{period.name.replace('/', '-').replace(' ', '-').lower()}.xlsx")
