"""The asset register's filters, figures and Excel download."""
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.models import CompanySettings

from .models import Asset
from django.utils.translation import gettext, gettext_lazy

KEYS = ("q", "category", "status", "condition", "department", "holder", "attention")
ATTENTION = {
    "service": gettext_lazy("Service due"),
    "warranty": gettext_lazy("Warranty ending"),
    "insurance": gettext_lazy("Insurance ending"),
    "unassigned": gettext_lazy("In use, no holder"),
}


def read_filters(get):
    f = {k: get.get(k, "").strip() for k in KEYS}
    f["show_disposed"] = get.get("disposed") == "1"
    return f


def apply(qs, f):
    from .services import SOON_DAYS
    today = timezone.localdate()
    soon = today + timedelta(days=SOON_DAYS)
    if f["status"] in Asset.Status.values:
        qs = qs.filter(status=f["status"])
    elif not f["show_disposed"]:
        qs = qs.exclude(status=Asset.Status.DISPOSED)
    if f["q"]:
        q = f["q"]
        qs = qs.filter(Q(tag__icontains=q) | Q(name__icontains=q) | Q(serial_number__icontains=q)
                       | Q(brand__icontains=q) | Q(model_name__icontains=q) | Q(location__icontains=q)
                       | Q(supplier__icontains=q) | Q(assigned_to__first_name__icontains=q)
                       | Q(assigned_to__last_name__icontains=q))
    if f["category"].isdigit():
        qs = qs.filter(category_id=int(f["category"]))
    if f["condition"] in Asset.Condition.values:
        qs = qs.filter(condition=f["condition"])
    if f["department"].isdigit():
        qs = qs.filter(department_id=int(f["department"]))
    if f["holder"] == "none":
        qs = qs.filter(assigned_to__isnull=True)
    elif f["holder"].isdigit():
        qs = qs.filter(assigned_to_id=int(f["holder"]))
    if f["attention"] == "service":
        qs = qs.filter(next_service__lte=soon)
    elif f["attention"] == "warranty":
        qs = qs.filter(warranty_expires__gte=today - timedelta(days=30), warranty_expires__lte=soon)
    elif f["attention"] == "insurance":
        qs = qs.filter(insurance_expires__gte=today - timedelta(days=30), insurance_expires__lte=soon)
    elif f["attention"] == "unassigned":
        qs = qs.filter(status=Asset.Status.IN_USE, assigned_to__isnull=True)
    return qs


def active_count(f):
    return sum(1 for k in KEYS if k != "q" and f[k]) + (1 if f["show_disposed"] else 0)


def totals(assets):
    """Cost and book value of a list of assets (those with a value only)."""
    cost = sum((a.purchase_cost for a in assets if a.purchase_cost is not None), Decimal("0"))
    value = sum((a.book_value for a in assets if a.book_value is not None), Decimal("0"))
    valued = sum(1 for a in assets if a.book_value is not None)
    return cost, value, valued


def describe(f, labels):
    words = [labels.get(k, "") for k in KEYS if f.get(k)]
    return " · ".join(str(w) for w in words if w) or gettext("All assets in the register")


COLUMNS = [(gettext_lazy("Tag"), 12), (gettext_lazy("Name"), 30), (gettext_lazy("Category"), 18), (gettext_lazy("Brand"), 14), (gettext_lazy("Model"), 16), (gettext_lazy("Serial number"), 18),
           (gettext_lazy("Status"), 16), (gettext_lazy("Condition"), 11), (gettext_lazy("Department"), 18), (gettext_lazy("Location"), 22), (gettext_lazy("Assigned to"), 22),
           (gettext_lazy("Assigned on"), 12), (gettext_lazy("Purchase date"), 13), (gettext_lazy("Supplier"), 20), (gettext_lazy("Invoice"), 14), (gettext_lazy("Purchase cost"), 15),
           (gettext_lazy("Depreciation"), 16), (gettext_lazy("Book value"), 15), (gettext_lazy("Warranty until"), 13), (gettext_lazy("Insured until"), 13),
           (gettext_lazy("Next service"), 13), (gettext_lazy("Disposed on"), 12), (gettext_lazy("Disposal"), 16), (gettext_lazy("Amount received"), 15)]
DATES = (12, 13, 19, 20, 21, 22)
MONEY = (16, 18, 24)


def workbook(assets, filters_text):
    company = CompanySettings.load()
    now = timezone.localtime()
    wb = Workbook()
    ws = wb.active
    ws.title = gettext("Assets")
    ws.append([gettext("{0} — Asset register").format(company.name)])
    ws["A1"].font = Font(size=14, bold=True)
    ws.append([gettext("Exported {0:%d %b %Y %H:%M} · {1} · amounts in {2}").format(now, filters_text, company.currency)])
    ws["A2"].font = Font(italic=True, color="666666")
    ws.append([])
    ws.append([title for title, _ in COLUMNS])
    fill = PatternFill("solid", fgColor="4F46E5")
    for col, (_title, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=4, column=col)
        cell.font, cell.fill, cell.alignment = Font(bold=True, color="FFFFFF"), fill, Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = width
    for a in assets:
        method = a.get_depreciation_display() if a.depreciates() else "—"
        if a.depreciation == Asset.Depreciation.STRAIGHT and a.depreciates():
            method += f" · {a.useful_life_years} yrs"
        elif a.depreciation == Asset.Depreciation.REDUCING and a.depreciates():
            method += f" · {a.depreciation_rate:g}%"
        ws.append([a.tag, a.name, a.category.name, a.brand, a.model_name, a.serial_number, a.get_status_display(),
                   a.get_condition_display(), a.department.name if a.department else "", a.location,
                   a.assigned_to.full_name if a.assigned_to else "", a.assigned_on, a.purchase_date, a.supplier,
                   a.invoice_number, a.purchase_cost, method, a.book_value, a.warranty_expires, a.insurance_expires,
                   a.next_service, a.disposed_on, a.get_disposal_method_display() if a.disposal_method else "",
                   a.disposal_amount])
        row = ws.max_row
        for col in DATES:
            ws.cell(row=row, column=col).number_format = "DD MMM YYYY"
        for col in MONEY:
            ws.cell(row=row, column=col).number_format = "#,##0.00"
    last = ws.max_row
    if assets:
        ws.append([])
        total = ws.max_row + 1
        ws.cell(row=total, column=1, value=gettext("Total · {0} assets").format(len(assets))).font = Font(bold=True)
        for col in (16, 18):
            letter = get_column_letter(col)
            cell = ws.cell(row=total, column=col, value=f"=SUM({letter}5:{letter}{last})")
            cell.number_format, cell.font = "#,##0.00", Font(bold=True)
    ws.freeze_panes = "C5"
    ws.auto_filter.ref = f"A4:{get_column_letter(len(COLUMNS))}{max(last, 4)}"

    by_cat = wb.create_sheet(gettext("By category"))
    by_cat.append([gettext("Category"), gettext("Assets"), gettext("Purchase cost"), gettext("Book value")])
    for col in range(1, 5):
        by_cat.cell(row=1, column=col).font, by_cat.cell(row=1, column=col).fill = Font(bold=True, color="FFFFFF"), fill
    by_cat.column_dimensions["A"].width, by_cat.column_dimensions["C"].width = 24, 16
    by_cat.column_dimensions["D"].width = 16
    groups = {}
    for a in assets:
        g = groups.setdefault(a.category.name, [0, Decimal("0"), Decimal("0")])
        g[0] += 1
        g[1] += a.purchase_cost or 0
        g[2] += a.book_value or 0
    for name, (n, cost, value) in sorted(groups.items()):
        by_cat.append([name, n, cost, value])
        for col in (3, 4):
            by_cat.cell(row=by_cat.max_row, column=col).number_format = "#,##0.00"

    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(buffer.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="assets-{now:%Y%m%d-%H%M}.xlsx"'
    return response
