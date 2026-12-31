"""Every report downloads as Excel or PDF.

Views build an Excel workbook; adding ?pdf=1 to the same address turns that
workbook into a PDF (see PdfExportMiddleware), so both always show the same figures."""
import re
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import column_index_from_string, get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SUM = re.compile(r"^=SUM\(([A-Z]+)(\d+):([A-Z]+)(\d+)\)$")


def table_response(company, title, columns, rows, filename, subtitle=""):
    """A simple list as .xlsx. columns: [(heading, width)]."""
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", " ", str(title))[:31]
    ws.append([company.name])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([str(title)])
    ws["A2"].font = Font(size=12, bold=True)
    ws.append([" · ".join(x for x in (str(subtitle), f"{timezone.localtime():%d %b %Y %H:%M}") if x)])
    ws.append([])
    ws.append([str(heading) for heading, _ in columns])
    for i, (_, width) in enumerate(columns, start=1):
        cell = ws.cell(row=5, column=i)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="4F46E5")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = width
    for row in rows:
        ws.append(list(row))
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str) and cell.value.startswith("="):
                cell.data_type = "s"  # typed text is never a formula
            elif isinstance(cell.value, (Decimal, float)):
                cell.number_format = "#,##0.00"
            elif isinstance(cell.value, (date, datetime)):
                cell.number_format = "DD MMM YYYY"
    ws.freeze_panes = "A6"
    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type=XLSX)
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


def _number(ws, value):
    """The value of a cell; =SUM() totals are added up, as there is no Excel to do it."""
    match = SUM.match(value) if isinstance(value, str) else None
    if not match:
        return value
    first, start, last, end = match.groups()
    total = 0
    for row in range(int(start), int(end) + 1):
        for col in range(column_index_from_string(first), column_index_from_string(last) + 1):
            item = _number(ws, ws.cell(row=row, column=col).value)
            if isinstance(item, (int, float, Decimal)):
                total += item
    return total


def _show(value, number_format):
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        has_time = isinstance(value, datetime) and (value.hour or value.minute)
        return value.strftime("%d %b %Y %H:%M" if has_time else "%d %b %Y")
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        if "%" in number_format:
            return f"{value:.1%}"
        if "0.00" in number_format:
            return f"{value:,.2f}"
        if "#,##0" in number_format:
            return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"
        return f"{value:g}" if isinstance(value, float) else str(value)
    return str(value)


def _escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")


def _rgb(color):
    value = getattr(color, "rgb", None)
    return colors.HexColor("#" + value[-6:]) if isinstance(value, str) else None


def workbook_pdf(content):
    wb = load_workbook(BytesIO(content))
    widest = max(sum(_widths(ws)) for ws in wb.worksheets)
    page = A4 if widest <= 95 else landscape(A4) if widest <= 170 else landscape(A3)
    margin = 10 * mm
    available = page[0] - 2 * margin - 12
    base = ParagraphStyle("cell", fontName="Helvetica", fontSize=8, leading=10)
    title = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=13, leading=17)
    story = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows()]
        # Single-cell lines above the first real row are the headings of the sheet.
        start = 0
        while start < len(rows) and sum(c.value not in (None, "") for c in rows[start]) <= 1 and not (
                rows[start] and rows[start][0].fill.fill_type):
            start += 1
        if story:
            story.append(PageBreak())
        for i, row in enumerate(rows[:start]):
            text = " ".join(_show(c.value, c.number_format) for c in row).strip()
            if text:
                story.append(Paragraph(_escape(text), title if i < 2 else base))
        story.append(Spacer(1, 4 * mm))
        body = rows[start:]
        if not body:
            continue
        widths = _widths(ws)
        widths, size = _fit(ws, body, widths, available)
        data, style, repeat = [], [("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)], 0
        for y, row in enumerate(body):
            alone = row[0].value not in (None, "") and all(c.value in (None, "") for c in row[1:])
            line = []
            for x, cell in enumerate(row):
                value = _number(ws, cell.value)
                text = _show(value, cell.number_format)
                right = isinstance(value, (int, float, Decimal)) or cell.alignment.horizontal == "right"
                white = str(getattr(cell.font.color, "rgb", "")).endswith("FFFFFF")
                look = ParagraphStyle("c", parent=base, fontSize=size, leading=size * 1.25, alignment=2 if right else 0,
                                      fontName="Helvetica-Bold" if cell.font.bold else "Helvetica",
                                      textColor=colors.white if white else colors.black)
                line.append(Paragraph(_escape(text), look) if text else "")
                fill = _rgb(cell.fill.fgColor) if cell.fill.fill_type == "solid" else None
                if fill:
                    style.append(("BACKGROUND", (x, y), (x, y), fill))
                if white and y == 0:
                    repeat = 1
            if alone:
                style.append(("SPAN", (0, y), (-1, y)))
            data.append(line)
        story.append(Table(data, colWidths=widths, repeatRows=repeat,
                           style=TableStyle(style), hAlign="LEFT", splitInRow=1))

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 7)
        canvas.drawRightString(page[0] - margin, 6 * mm, str(doc.page))

    out = BytesIO()
    SimpleDocTemplate(out, pagesize=page, leftMargin=margin, rightMargin=margin, topMargin=margin,
                      bottomMargin=margin).build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()


def _fit(ws, rows, widths, available):
    """(column widths in points, font size): every column is at least as wide as its
    longest word, so amounts and numbers are never broken in two."""
    scale = min(available / sum(widths), 2.2 * mm)
    for size in (8, 7, 6, 5):
        least = [8] * len(widths)
        for row in rows:
            if all(c.value in (None, "") for c in row[1:]):
                continue  # a heading across the whole row
            for x, cell in enumerate(row):
                font = "Helvetica-Bold" if cell.font.bold else "Helvetica"
                for word in _show(_number(ws, cell.value), cell.number_format).split():
                    # very long unbroken text (an email, a link) may wrap
                    least[x] = max(least[x], min(stringWidth(word, font, size) + 7, 130))
        if sum(least) <= available:
            break
    total = min(available, max(sum(widths) * scale, sum(least)))
    wanted = [max(w * scale - low, 0) for w, low in zip(widths, least)]
    spare, asked = max(total - sum(least), 0), sum(wanted) or 1
    fitted = [low + spare * want / asked for low, want in zip(least, wanted)]
    shrink = min(1, available / sum(fitted))
    return [w * shrink for w in fitted], size


def _widths(ws):
    return [ws.column_dimensions[get_column_letter(i)].width or 12 for i in range(1, ws.max_column + 1)]


class PdfExportMiddleware:
    """?pdf=1 on an Excel download gives the same report as a PDF. The view has
    already checked who may see it."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.GET.get("pdf") != "1" or response.status_code != 200 or response.get("Content-Type") != XLSX:
            return response
        name = response["Content-Disposition"].split('filename="')[-1].rstrip('"').removesuffix(".xlsx")
        pdf = HttpResponse(workbook_pdf(response.content), content_type="application/pdf")
        pdf["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
        return pdf
