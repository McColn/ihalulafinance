"""Excel downloads of the statements and of the company report."""
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

MONEY = '#,##0.00;[Red]-#,##0.00;"-"'
HEAD = PatternFill("solid", fgColor="1F2A6B")
SUB = PatternFill("solid", fgColor="E8EAF6")
TOTAL = Border(top=Side(style="thin"), bottom=Side(style="double"))


class Sheet:
    def __init__(self, ws, company, title, subtitle, widths):
        self.ws = ws
        ws.append([company.name])
        ws["A1"].font = Font(size=14, bold=True)
        ws.append([title])
        ws["A2"].font = Font(size=12, bold=True)
        ws.append([subtitle])
        ws.append([f"Prepared {timezone.localtime():%d %b %Y %H:%M}"])
        ws["A4"].font = Font(italic=True, color="777777")
        ws.append([])
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w

    def header(self, *cols):
        self.ws.append(list(cols))
        for i in range(1, len(cols) + 1):
            c = self.ws.cell(row=self.ws.max_row, column=i)
            c.font, c.fill = Font(bold=True, color="FFFFFF"), HEAD
            if i > 1:
                c.alignment = Alignment(horizontal="right")

    def section(self, label):
        self.ws.append([label])
        row = self.ws.max_row
        for i in range(1, self.ws.max_column + 1):
            self.ws.cell(row=row, column=i).fill = SUB
        self.ws.cell(row=row, column=1).font = Font(bold=True)

    def row(self, *values, bold=False, total=False, money_from=2):
        self.ws.append(list(values))
        r = self.ws.max_row
        for i, v in enumerate(values, start=1):
            c = self.ws.cell(row=r, column=i)
            if i >= money_from and isinstance(v, (int, float)) or (i >= money_from and hasattr(v, "quantize")):
                c.number_format = MONEY
            if bold or total:
                c.font = Font(bold=True)
            if total and i >= money_from:
                c.border = TOTAL

    def blank(self):
        self.ws.append([])


def respond(wb, filename):
    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(buffer.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def trial_balance(tb, company):
    wb = Workbook()
    s = Sheet(wb.active, company, "Trial balance", f"As at {tb['as_of']:%d %B %Y}", [12, 44, 20, 20])
    wb.active.title = "Trial balance"
    s.header("Code", "Account", "Debit", "Credit")
    for g in tb["groups"]:
        s.section(g["label"])
        for r in g["rows"]:
            s.row(r["account"].code, r["account"].name, r["debit"] or None, r["credit"] or None, money_from=3)
    s.row("", "Total", tb["debit"], tb["credit"], total=True, money_from=3)
    s.row("", "Balanced" if tb["balanced"] else f"Difference {tb['difference']:,.2f}", bold=True, money_from=3)
    return respond(wb, f"trial-balance-{tb['as_of']:%Y-%m-%d}.xlsx")


def balance_sheet(bs, cmp, company):
    wb = Workbook()
    ws = wb.active
    ws.title = "Balance sheet"
    s = Sheet(ws, company, "Balance sheet (statement of financial position)", f"As at {bs['as_of']:%d %B %Y}",
              [48, 20, 20])
    s.header("", f"{bs['as_of']:%d %b %Y}", f"{cmp['as_of']:%d %b %Y}" if cmp else "")

    def amount_of(stmt, account, label=None):
        if not stmt:
            return None
        for group in ("assets", "liabilities"):
            for sec in stmt[group]:
                for r in sec["rows"]:
                    if r["account"] == account:
                        return r["amount"]
        for r in stmt["equity_rows"]:
            if (account is not None and r["account"] == account) or (account is None and r.get("label") == label):
                return r["amount"]
        return None

    s.section("ASSETS")
    for sec in bs["assets"]:
        s.row(sec["label"], bold=True)
        for r in sec["rows"]:
            s.row("   " + r["account"].name, r["amount"], amount_of(cmp, r["account"]))
        s.row("   Total " + sec["label"].lower(), sec["total"], None, bold=True)
    s.row("TOTAL ASSETS", bs["total_assets"], cmp["total_assets"] if cmp else None, total=True)
    s.blank()
    s.section("LIABILITIES AND EQUITY")
    for sec in bs["liabilities"]:
        s.row(sec["label"], bold=True)
        for r in sec["rows"]:
            s.row("   " + r["account"].name, r["amount"], amount_of(cmp, r["account"]))
        s.row("   Total " + sec["label"].lower(), sec["total"], None, bold=True)
    s.row("Total liabilities", bs["total_liabilities"], cmp["total_liabilities"] if cmp else None, bold=True)
    s.row("Equity", bold=True)
    for r in bs["equity_rows"]:
        label = r["account"].name if r["account"] else r["label"]
        s.row("   " + label, r["amount"], amount_of(cmp, r["account"]) if r["account"] else None)
    s.row("Total equity", bs["total_equity"], cmp["total_equity"] if cmp else None, bold=True)
    s.row("TOTAL LIABILITIES AND EQUITY", bs["total_claims"], cmp["total_claims"] if cmp else None, total=True)
    s.blank()
    s.row("Balanced" if bs["balanced"] else f"Difference {bs['difference']:,.2f}", bold=True)
    return respond(wb, f"balance-sheet-{bs['as_of']:%Y-%m-%d}.xlsx")


def income_statement(pl, cmp, company):
    wb = Workbook()
    ws = wb.active
    ws.title = "Income statement"
    s = Sheet(ws, company, "Income statement (profit and loss)", f"{pl['start']:%d %b %Y} – {pl['end']:%d %b %Y}",
              [48, 20, 20])
    s.header("", f"{pl['start']:%d %b %Y} – {pl['end']:%d %b %Y}",
             f"{cmp['start']:%d %b %Y} – {cmp['end']:%d %b %Y}" if cmp else "")

    def prev(group, account):
        if not cmp:
            return None
        for sec in cmp[group]:
            for r in sec["rows"]:
                if r["account"] == account:
                    return r["amount"]
        return None

    for group, title, total, ctotal in (("income", "INCOME", pl["total_income"], cmp and cmp["total_income"]),
                                        ("expenses", "EXPENSES", pl["total_expenses"], cmp and cmp["total_expenses"])):
        s.section(title)
        for sec in pl[group]:
            s.row(sec["label"], bold=True)
            for r in sec["rows"]:
                s.row("   " + r["account"].name, r["amount"], prev(group, r["account"]))
            s.row("   Total " + sec["label"].lower(), sec["total"], None, bold=True)
        s.row(f"Total {title.lower()}", total, ctotal, total=True)
        s.blank()
    s.row("NET PROFIT / (LOSS)", pl["net"], cmp["net"] if cmp else None, total=True)
    return respond(wb, f"income-statement-{pl['start']:%Y%m%d}-{pl['end']:%Y%m%d}.xlsx")


def ledger(led, company):
    wb = Workbook()
    ws = wb.active
    ws.title = led["account"].code
    s = Sheet(ws, company, f"Ledger · {led['account']}", f"{led['start']:%d %b %Y} – {led['end']:%d %b %Y}",
              [13, 46, 30, 18, 18, 20])
    s.header("Date", "Description", "Against", "Debit", "Credit", "Balance")
    s.row(None, "Balance brought forward", "", None, None, led["opening"], bold=True, money_from=4)
    for r in led["rows"]:
        s.row(r["t"].date, r["t"].description, r["against"], r["line"].debit or None, r["line"].credit or None,
              r["balance"], money_from=4)
        ws.cell(row=ws.max_row, column=1).number_format = "DD MMM YYYY"
    s.row(None, "Totals and closing balance", "", led["debit"], led["credit"], led["closing"], total=True,
          money_from=4)
    return respond(wb, f"ledger-{led['account'].code}-{led['end']:%Y-%m-%d}.xlsx")


def company_report(data, start, end, label, company):
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    f, b = data["finance"], data["books"]
    s = Sheet(ws, company, "Company report", label, [44, 22, 18])
    s.header("Figure", "Value", "")
    rows = [
        ("FINANCE", None),
        ("Money in", f["money_in"]), ("Money out (expenses)", f["money_out"]), ("Net cash flow", f["net"]),
        ("Revenue", b["pl"]["revenue"]), ("Total income", b["pl"]["total_income"]),
        ("Total expenses (incl. depreciation)", b["pl"]["total_expenses"]), ("Net profit / (loss)", b["pl"]["net"]),
        (f"Cash, bank & mobile money on {end:%d %b %Y}", b["bs"]["cash"]),
        ("Total assets", b["bs"]["total_assets"]), ("Total liabilities", b["bs"]["total_liabilities"]),
        ("Total equity", b["bs"]["total_equity"]),
        ("PAYROLL", None),
        ("Payrolls (approved)", data["payroll"]["approved"]), ("Gross pay", data["payroll"]["total_gross"]),
        ("Take-home pay", data["payroll"]["total_net"]), ("Employer contributions", data["payroll"]["total_employer"]),
        ("Total cost to company", data["payroll"]["total_cost"]),
        ("PAYMENT REQUESTS", None),
        ("Requests written", data["requests"]["total"]), ("Paid in the period", data["requests"]["paid_count"]),
        ("Amount paid", data["requests"]["paid_amount"]), ("Still open", data["requests"]["open"]),
        ("ASSETS", None),
        ("Assets held", data["assets"]["count"]), ("Purchase cost", data["assets"]["cost"]),
        ("Book value", data["assets"]["book"]), ("Bought in the period", data["assets"]["bought"]),
        ("Disposed of in the period", data["assets"]["disposed"]),
        ("Maintenance jobs", data["assets"]["maintenance"]), ("Maintenance cost", data["assets"]["maintenance_cost"]),
        ("LEAVE", None),
        ("Leave requests", data["leaves"]["requests"]), ("Approved", data["leaves"]["approved"]),
        ("Days taken", data["leaves"]["days"]), ("People who took leave", data["leaves"]["people"]),
        ("DOCUMENTS", None),
        ("Uploads", data["documents"]["uploads"]), ("Files opened or downloaded", data["documents"]["opened"]),
        ("Access requests granted", data["documents"]["granted"]),
        ("Library total", data["documents"]["library"]), ("Folders", data["documents"]["folders"]),
        ("PEOPLE", None),
        ("Active employees", data["people"]["active"]), ("Joined in the period", data["people"]["joined"]),
    ]
    counts = {"Payrolls (approved)", "Requests written", "Paid in the period", "Still open", "Assets held",
              "Bought in the period", "Disposed of in the period", "Maintenance jobs", "Leave requests", "Approved",
              "Days taken", "People who took leave", "Uploads", "Files opened or downloaded", "Access requests granted", "Library total", "Folders",
              "Active employees", "Joined in the period"}
    for label_, value in rows:
        if value is None:
            s.section(label_)
        else:
            s.row(label_, value)
            if label_ in counts:
                ws.cell(row=ws.max_row, column=2).number_format = "#,##0.##"

    m = Sheet(wb.create_sheet("Monthly cash flow"), company, "Money in and out by month", label, [16, 20, 20, 20])
    m.header("Month", "Money in", "Money out", "Net")
    for r in f["months"]:
        m.row(f"{r['month']:%b %Y}", r["in"], r["out"], r["net"])
    m.row("Total", f["money_in"], f["money_out"], f["net"], total=True)

    c = Sheet(wb.create_sheet("By category"), company, "Money in and expenses by category", label, [36, 20, 10])
    for title, items in (("Money in", f["by_in"]), ("Expenses", f["by_out"])):
        c.section(title)
        c.header("Category", "Amount", "Records")
        for r in items:
            c.row(r["label"], r["value"], r["n"])
            c.ws.cell(row=c.ws.max_row, column=3).number_format = "0"
        c.blank()

    p = Sheet(wb.create_sheet("Payroll"), company, "Payrolls", label, [18, 12, 18, 18, 18, 18, 18, 14])
    p.header("Month", "Staff", "Gross", "Deductions", "Take-home", "Employer", "Total cost", "Status")
    for r in data["payroll"]["runs"]:
        x = r["p"]
        p.row(x.label, x.employee_count, x.total_gross, x.total_deductions, x.total_net, x.total_employer,
              x.total_cost, x.get_status_display(), money_from=3)
    return respond(wb, f"company-report-{start:%Y%m%d}-{end:%Y%m%d}.xlsx")
