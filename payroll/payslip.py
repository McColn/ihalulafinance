"""PDF payslips, one A4 page per employee."""
from io import BytesIO

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

INK = colors.HexColor("#0f172a")
MUTED = colors.HexColor("#64748b")
LINE = colors.HexColor("#e2e8f0")
SOFT = colors.HexColor("#f8fafc")
PRIMARY = colors.HexColor("#4f46e5")
GREEN = colors.HexColor("#047857")
GREEN_SOFT = colors.HexColor("#e7f8f0")
RED = colors.HexColor("#be123c")

WIDTH = A4[0] - 36 * mm


def _style(name, **kw):
    base = {"fontName": "Helvetica", "fontSize": 9.5, "leading": 13, "textColor": INK}
    base.update(kw)
    return ParagraphStyle(name, **base)


S = {
    "company": _style("company", fontName="Helvetica-Bold", fontSize=15, leading=19),
    "small": _style("small", fontSize=8.5, leading=11.5, textColor=MUTED),
    "title": _style("title", fontName="Helvetica-Bold", fontSize=22, leading=26, textColor=PRIMARY, alignment=TA_RIGHT),
    "period": _style("period", fontName="Helvetica-Bold", fontSize=11, leading=15, alignment=TA_RIGHT),
    "right_small": _style("right_small", fontSize=8.5, leading=11.5, textColor=MUTED, alignment=TA_RIGHT),
    "label": _style("label", fontSize=7.5, leading=10, textColor=MUTED),
    "value": _style("value", fontName="Helvetica-Bold", fontSize=9.5, leading=12.5),
    "cell": _style("cell"),
    "cell_bold": _style("cell_bold", fontName="Helvetica-Bold"),
    "basis": _style("basis", fontSize=8, leading=10.5, textColor=MUTED),
    "num": _style("num", alignment=TA_RIGHT),
    "num_bold": _style("num_bold", fontName="Helvetica-Bold", alignment=TA_RIGHT),
    "num_red": _style("num_red", alignment=TA_RIGHT, textColor=RED),
    "head": _style("head", fontName="Helvetica-Bold", fontSize=7.5, leading=10, textColor=MUTED),
    "head_num": _style("head_num", fontName="Helvetica-Bold", fontSize=7.5, leading=10, textColor=MUTED,
                       alignment=TA_RIGHT),
    "net_label": _style("net_label", fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=GREEN),
    "net_value": _style("net_value", fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=GREEN,
                        alignment=TA_RIGHT),
    "note": _style("note", fontSize=8, leading=11, textColor=MUTED),
    "flag": _style("flag", fontName="Helvetica-Bold", fontSize=9, leading=13, textColor=RED, alignment=TA_RIGHT),
}


def amount(value):
    return f"{value:,.2f}"


def esc(text):
    return (str(text or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _logo(company):
    if not company.logo:
        return None
    try:
        img = Image(company.logo.path)
        ratio = img.imageWidth / float(img.imageHeight or 1)
        img.drawHeight = 15 * mm
        img.drawWidth = min(15 * mm * ratio, 40 * mm)
        return img
    except Exception:  # missing file or a format reportlab cannot read
        return None


def _header(entry, company):
    p = entry.payroll
    contact = " · ".join(esc(x) for x in (company.address, company.phone, company.email, company.website) if x)
    left = [Paragraph(esc(company.name), S["company"])]
    if company.motto:
        left.append(Paragraph(esc(company.motto), S["small"]))
    if contact:
        left.append(Paragraph(contact, S["small"]))
    logo = _logo(company)
    if logo:
        left = Table([[logo, left]], colWidths=[logo.drawWidth + 4 * mm, None],
                     style=[("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)])
    right = [Paragraph("PAYSLIP", S["title"]), Paragraph(esc(p.label), S["period"]),
             Paragraph(f"Pay date {p.pay_date:%d %b %Y}", S["right_small"])]
    if not p.is_approved:
        right.append(Paragraph("CANCELLED" if p.is_cancelled else "PENDING APPROVAL", S["flag"]))
    t = Table([[left, right]], colWidths=[WIDTH * 0.62, WIDTH * 0.38])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ("LINEBELOW", (0, 0), (-1, 0), 1.5, PRIMARY),
    ]))
    return t


def _info(entry):
    p = entry.payroll

    def cell(label, value):
        return [Paragraph(label.upper(), S["label"]), Paragraph(esc(value) or "—", S["value"])]

    rows = [
        [cell("Employee", entry.full_name), cell("Employee ID", entry.employee_no),
         cell("Pay period", f"1 – {p.pay_date:%d %b %Y}")],
        [cell("Job title", entry.job_title), cell("Department", entry.department), cell("Currency", p.currency)],
    ]
    t = Table(rows, colWidths=[WIDTH / 3] * 3)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), SOFT),
        ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return t


def _lines_table(title, rows, total_label, total, minus=False):
    data = [[Paragraph(title.upper(), S["head"]), Paragraph("", S["head"]), Paragraph("AMOUNT", S["head_num"])]]
    for name, basis, value in rows:
        data.append([Paragraph(esc(name), S["cell_bold"]), Paragraph(esc(basis), S["basis"]),
                     Paragraph(("-" if minus else "") + amount(value), S["num_red" if minus else "num"])])
    if not rows:
        data.append([Paragraph("None", S["basis"]), "", ""])
    data.append([Paragraph(total_label, S["cell_bold"]), "",
                 Paragraph(("-" if minus and total else "") + amount(total), S["num_bold"])])
    t = Table(data, colWidths=[WIDTH * 0.34, WIDTH * 0.42, WIDTH * 0.24])
    t.setStyle(TableStyle([
        ("SPAN", (0, 0), (1, 0)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, LINE),
        ("LINEBELOW", (0, 1), (-1, -2), 0.4, LINE),
        ("BACKGROUND", (0, -1), (-1, -1), SOFT),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, LINE),
    ]))
    return t


def _net(entry):
    t = Table([[Paragraph("NET PAY (TAKE-HOME)", S["net_label"]),
                Paragraph(f"{esc(entry.payroll.currency)} {amount(entry.net)}", S["net_value"])]],
              colWidths=[WIDTH * 0.5, WIDTH * 0.5])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), GREEN_SOFT),
        ("BOX", (0, 0), (-1, -1), 0.8, GREEN),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    return t


def _payslip(entry, company):
    p = entry.payroll
    story = [_header(entry, company), Spacer(1, 12), _info(entry), Spacer(1, 14)]
    story.append(_lines_table("Earnings", [("Gross salary", "Monthly salary", entry.gross)],
                              "Total earnings", entry.gross))
    story.append(Spacer(1, 10))
    story.append(_lines_table("Deductions", entry.deduction_lines(), "Total deductions",
                              entry.total_deductions, minus=True))
    story.append(Spacer(1, 12))
    story.append(_net(entry))
    contributions = [line for line in entry.employer_lines() if line[0].startswith(("NSSF", "NHIF"))]
    if contributions:
        story.append(Spacer(1, 14))
        story.append(_lines_table("Paid by the company for you (not deducted)", contributions,
                                  "Total contributions", sum(line[2] for line in contributions)))
    story.append(Spacer(1, 14))
    if entry.paye or entry.nssf or entry.nhif:
        story.append(Paragraph(
            f"Taxable income {p.currency} {amount(entry.taxable)} (gross less NSSF and NHIF). "
            "PAYE follows the Tanzania mainland monthly bands.", S["note"]))
    story.append(Paragraph(
        f"Generated by {esc(company.name)} on {timezone.localtime():%d %b %Y}. "
        "This payslip is computer generated and needs no signature.", S["note"]))
    return story


def render(entries, company):
    """A PDF with one payslip page per entry, as bytes."""
    buffer = BytesIO()
    first = entries[0]
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
        title=(f"Payslip {first.full_name} {first.payroll.label}" if len(entries) == 1
               else f"Payslips {first.payroll.label}"),
        author=company.name,
    )
    story = []
    for i, entry in enumerate(entries):
        if i:
            story.append(PageBreak())
        story += _payslip(entry, company)
    doc.build(story)
    return buffer.getvalue()
