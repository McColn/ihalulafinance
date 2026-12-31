"""Excel download of the cash flow, with the same filters as the page."""
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.models import CompanySettings

MONEY = "#,##0.00"
HEADER_FILL = PatternFill("solid", fgColor="4F46E5")
IN_FONT, OUT_FONT = Font(color="047857"), Font(color="BE123C")


def _header(ws, row, columns):
    for col, (title, width) in enumerate(columns, start=1):
        cell = ws.cell(row=row, column=col, value=title)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = width


def _title(ws, company, heading, filters, now):
    ws.append([f"{company.name} — {heading}"])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([f"Exported {now:%d %b %Y %H:%M} · {filters} · amounts in {company.currency}"])
    ws["A2"].font = Font(italic=True, color="666666")
    ws.append([])


def cash_flow_workbook(rows, months, filters, show_in, show_out):
    company = CompanySettings.load()
    now = timezone.localtime()
    wb = Workbook()

    ws = wb.active
    ws.title = "Cash flow"
    _title(ws, company, "Cash flow", filters, now)
    columns = [("Date", 13), ("Direction", 11), ("Category", 22), ("Description", 40), ("From / paid to", 26),
               ("Method / type", 22), ("Reference", 18), ("Account", 22), ("Payroll / request", 20)]
    if show_in:
        columns.append(("Money in", 16))
    if show_out:
        columns.append(("Money out", 16))
    _header(ws, 4, columns)
    first = 5
    in_col = 10 if show_in else None
    out_col = (11 if show_in else 10) if show_out else None
    for r in rows:
        line = [r["date"], "In" if r["flow"] == "in" else "Out", r["category"], r["title"], r["party"],
                r["kind"], r["reference"], r["account"], r["link"][0] if r["link"] else ""]
        if show_in:
            line.append(r["amount"] if r["flow"] == "in" else None)
        if show_out:
            line.append(r["amount"] if r["flow"] == "out" else None)
        ws.append(line)
        n = ws.max_row
        ws.cell(row=n, column=1).number_format = "DD MMM YYYY"
        ws.cell(row=n, column=2).font = IN_FONT if r["flow"] == "in" else OUT_FONT
        for col in (in_col, out_col):
            if col:
                ws.cell(row=n, column=col).number_format = MONEY
    last = ws.max_row
    if rows:
        ws.append([])
        total_row = ws.max_row + 1
        ws.cell(row=total_row, column=1, value="Total").font = Font(bold=True)
        for col in (in_col, out_col):
            if col:
                letter = get_column_letter(col)
                cell = ws.cell(row=total_row, column=col, value=f"=SUM({letter}{first}:{letter}{last})")
                cell.number_format, cell.font = MONEY, Font(bold=True)
        if in_col and out_col:
            net_row = total_row + 1
            ws.cell(row=net_row, column=1, value="Net cash flow (in − out)").font = Font(bold=True)
            cell = ws.cell(row=net_row, column=out_col, value=f"={get_column_letter(in_col)}{total_row}"
                                                               f"-{get_column_letter(out_col)}{total_row}")
            cell.number_format, cell.font = MONEY, Font(bold=True)
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:{get_column_letter(len(columns))}{max(last, 4)}"

    summary = wb.create_sheet("By month")
    _title(summary, company, "Cash flow by month", filters, now)
    _header(summary, 4, [("Month", 18), ("Money in", 16), ("Money out", 16), ("Net", 16)])
    for _y, _m, label, money_in, money_out, net in months:
        summary.append([label, money_in, money_out, net])
        for col in (2, 3, 4):
            summary.cell(row=summary.max_row, column=col).number_format = MONEY
    if months:
        n = summary.max_row
        summary.append(["Total", f"=SUM(B5:B{n})", f"=SUM(C5:C{n})", f"=SUM(D5:D{n})"])
        for col in range(1, 5):
            cell = summary.cell(row=summary.max_row, column=col)
            cell.font = Font(bold=True)
            if col > 1:
                cell.number_format = MONEY
    summary.freeze_panes = "A5"

    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(buffer.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="cash-flow-{now:%Y%m%d-%H%M}.xlsx"'
    return response
