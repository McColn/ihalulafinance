from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.models import CompanySettings

COLUMNS = [
    ("Employee ID", 13), ("First name", 16), ("Last name", 16), ("Email", 30), ("Phone", 17),
    ("Gender", 10), ("Department", 20), ("Job title", 24), ("Employment type", 16), ("Reports to", 22),
    ("Date joined", 13), ("Contract start", 14), ("Contract due", 14), ("Contract status", 22),
    ("Status", 10), ("Roles", 26),
]


SALARY_COLUMNS = [("Gross salary", 15), ("Total deductions", 16), ("Take-home", 15)]


def employees_workbook(queryset, filter_lines, alert_days=30, include_salary=False):
    company = CompanySettings.load()
    columns = COLUMNS + (SALARY_COLUMNS if include_salary else [])
    wb = Workbook()
    ws = wb.active
    ws.title = "Employees"
    now = timezone.localtime()

    ws.append([f"{company.name} — Employees"])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([f"Exported {now:%d %b %Y %H:%M} · " + ("; ".join(filter_lines) if filter_lines else "All employees")])
    ws["A2"].font = Font(italic=True, color="666666")
    ws.append([])

    header_row = 4
    ws.append([title for title, _width in columns])
    fill = PatternFill("solid", fgColor="4F46E5")
    for col, (_title, width) in enumerate(columns, start=1):
        cell = ws.cell(row=header_row, column=col)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
        cell.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = width

    for e in queryset:
        row = [
            e.employee_no, e.first_name, e.last_name, e.email, e.phone or "",
            e.get_gender_display(), e.department.name if e.department else "", e.job_title,
            e.get_employment_type_display(), e.manager.full_name if e.manager else "",
            e.date_joined, e.contract_start, e.contract_end, e.contract_info(alert_days).label,
            e.status_label, ", ".join(g.name for g in e.groups.all()),
        ]
        if include_salary:
            salary = e.salary_breakdown(company)
            row += [salary.gross, salary.total, salary.net] if salary else ["", "", ""]
        ws.append(row)
        for col in (11, 12, 13):
            ws.cell(row=ws.max_row, column=col).number_format = "DD MMM YYYY"
        if include_salary:
            for col in range(len(COLUMNS) + 1, len(columns) + 1):
                ws.cell(row=ws.max_row, column=col).number_format = "#,##0.00"

    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(columns))}{max(ws.max_row, header_row)}"

    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(buffer.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="employees-{now:%Y%m%d-%H%M}.xlsx"'
    return response
