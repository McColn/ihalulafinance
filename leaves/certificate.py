"""The form an employee prints for leave that needs a certificate (e.g. sick leave):
their details and the leave at the top, and a part for the doctor (or other
authority) to fill in, sign and stamp. The signed form is then uploaded."""
from io import BytesIO

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image, KeepInFrame, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from payroll.payslip import LINE, MUTED, PRIMARY, S, SOFT, WIDTH, _logo, _style, esc

H2 = _style("h2", fontName="Helvetica-Bold", fontSize=11.5, leading=15, textColor=PRIMARY)
BODY = _style("body", fontSize=9.5, leading=14)
TITLE = _style("leave_title", fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=PRIMARY, alignment=2)
RIGHT = _style("leave_right", fontSize=9, leading=12, textColor=MUTED, alignment=2)


def _header(req, company):
    contact = " · ".join(esc(x) for x in (company.address, company.phone, company.email) if x)
    left = [Paragraph(esc(company.name), S["company"])]
    if contact:
        left.append(Paragraph(contact, S["small"]))
    logo = _logo(company)
    if logo:
        left = Table([[logo, left]], colWidths=[logo.drawWidth + 4 * mm, None],
                     style=[("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)])
    label = req.leave_type.certificate_label or "Certificate"
    right = [Paragraph(esc(label.upper()), TITLE), Paragraph(f"{req.number} · {esc(req.leave_type.name)}", RIGHT),
             Paragraph(f"Printed {timezone.localtime():%d %b %Y}", RIGHT)]
    t = Table([[left, right]], colWidths=[WIDTH * 0.55, WIDTH * 0.45])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                           ("LINEBELOW", (0, 0), (-1, 0), 1.5, PRIMARY)]))
    return t


def _facts(rows):
    def cell(label, value):
        return [Paragraph(label.upper(), S["label"]), Paragraph(esc(value) or "—", S["value"])]
    data = [[cell(a, b) for a, b in row] for row in rows]
    t = Table(data, colWidths=[WIDTH / 3] * 3)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), SOFT), ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 10),
                           ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    return t


HALF = WIDTH / 2
INNER = HALF - 4 * mm  # a box inside half a row


def _blank(label, height=9 * mm, width=INNER):
    t = Table([[Paragraph(esc(label), S["label"])], [""]], colWidths=[width], rowHeights=[5 * mm, height])
    t.setStyle(TableStyle([("LINEBELOW", (0, 1), (-1, 1), 0.7, colors.HexColor("#94a3b8")),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return t


def _pair(a, b):
    t = Table([[a, b]], colWidths=[HALF, HALF], spaceBefore=2)
    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    return t


def _picture(file, width, height):
    """A signature or stamp scaled to fit the box, or nothing when there is none."""
    if not file:
        return ""
    try:
        with file.open("rb") as handle:
            data = BytesIO(handle.read())
        w, h = ImageReader(data).getSize()
    except (OSError, ValueError):
        return ""
    scale = min(width / w, height / h)
    data.seek(0)
    return Image(data, width=w * scale, height=h * scale, mask="auto")


def _signed(label, picture, width, height=17 * mm, note=""):
    """A line to sign on, with the saved signature or stamp already on it when there is one."""
    caption = f"{label} · {note}" if note else label
    t = Table([[picture], [Paragraph(esc(caption), S["label"])]], colWidths=[width], rowHeights=[height, 5 * mm])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.7, colors.HexColor("#94a3b8")),
                           ("VALIGN", (0, 0), (-1, 0), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return t


def _clip(text, limit):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def certificate_pdf(req, company):
    """Always exactly one A4 page: whatever does not fit is scaled down, never carried over."""
    buffer = BytesIO()
    margin, top = (A4[0] - WIDTH) / 2 - 6, 12 * mm  # 6 = the frame's own padding
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=top,
                            bottomMargin=top, title=f"{req.number} {req.leave_type.certificate_label}")
    e = req.employee
    story = [_header(req, company), Spacer(1, 4 * mm), Paragraph("1 · Employee and leave", H2), Spacer(1, 2 * mm),
             _facts([[("Employee", e.full_name), ("Employee ID", e.employee_no), ("Department",
                                                                                e.department.name if e.department else "")],
                     [("Job title", e.job_title), ("Leave", req.leave_type.name), ("Days", f"{req.days:g}")],
                     [("From", f"{req.start_date:%d %b %Y}"), ("To", f"{req.end_date:%d %b %Y}"),
                      ("Phone", e.phone or "")]])]
    if req.reason:
        story += [Spacer(1, 2 * mm), Paragraph(f"<b>Reason given:</b> {esc(_clip(req.reason, 300))}", BODY)]
    # The saved signature goes on only if the employee applied themselves (not when HR recorded it).
    applied = req.steps.filter(action="submitted", author=e).exists()
    story += [
        Spacer(1, 2 * mm),
        _pair(_signed("Employee signature", _picture(e.signature if applied else None, 55 * mm, 15 * mm), INNER), ""),
        Spacer(1, 4 * mm), Paragraph("2 · To be completed by the medical practitioner", H2), Spacer(1, 1 * mm),
        Paragraph("I certify that I examined the employee named above and that, in my opinion, they were / are "
                  "unfit for work for the period stated below.", BODY), Spacer(1, 2 * mm),
        _pair(_blank("Date examined"), _blank("Unfit for work from … to …")),
        _blank("Diagnosis or remarks (optional, as the law allows)", 14 * mm, WIDTH),
        _pair(_blank("Fit to return to work on"), _blank("Light duties recommended? (yes / no)")),
        _pair(_blank("Name of the practitioner"), _blank("Registration number")),
        _pair(_blank("Hospital / clinic"), _blank("Phone")),
        Spacer(1, 2 * mm),
        _pair(_blank("Signature", 18 * mm), _blank("Doctor's official stamp and date", 18 * mm)),
        Spacer(1, 4 * mm), Paragraph("3 · For the office", H2), Spacer(1, 1 * mm),
    ]
    approver = req.decided_by if req.status == "approved" else None
    story += [
        _pair(_signed("Approved by", _picture(approver.signature if approver else None, 55 * mm, 22 * mm), INNER,
                      24 * mm, approver.full_name if approver else ""),
              _signed("Company stamp", _picture(company.stamp, 45 * mm, 23 * mm), INNER, 24 * mm)),
        Spacer(1, 2 * mm),
        Paragraph(f"Upload this signed form in the system on leave <b>{req.number}</b> (Leaves → My leaves). "
                  "It is verified by HR. A form that is not signed and stamped by the doctor is not accepted.", BODY),
    ]
    doc.build([KeepInFrame(WIDTH, doc.height - 12, story, mode="shrink")])
    return buffer.getvalue()
