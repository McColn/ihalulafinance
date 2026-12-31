"""
Permissions offered in the role editor, grouped for display.

Each entry is "<app_label>.<codename>" with a plain-language label. Views
check them with `@permission_required(...)` / `user.has_perm(...)`.
"""
from django.contrib.auth.models import Permission
from django.db.models import Q
from django.utils.translation import gettext_lazy

CATALOG = [
    (gettext_lazy("Employees"), "users", [
        ("employees.view_employee", gettext_lazy("View employees")),
        ("employees.add_employee", gettext_lazy("Add employees")),
        ("employees.change_employee", gettext_lazy("Edit employees and change their status")),
        ("employees.delete_employee", gettext_lazy("Delete employees")),
        ("employees.export_employee", gettext_lazy("Export employees to Excel")),
        ("employees.manage_access", gettext_lazy("Assign roles and set passwords")),
        ("employees.impersonate", gettext_lazy("Log in as another employee with full access, their chats included; superuser accounts only by a superuser")),
        ("employees.manage_acting", gettext_lazy("Appoint acting leaders (Ag. / Kaimu) for any leader (leaders can always appoint their own)")),
    ]),
    (gettext_lazy("Salaries"), "wallet", [
        ("employees.view_salary", gettext_lazy("View salaries, deductions and take-home pay")),
        ("employees.change_salary", gettext_lazy("Edit salaries and deductions")),
    ]),
    (gettext_lazy("Payroll"), "file", [
        ("payroll.view_payroll", gettext_lazy("View payrolls and download any employee's payslip")),
        ("payroll.add_payroll", gettext_lazy("Run the monthly payroll and submit it for approval")),
        ("payroll.approve_payroll", gettext_lazy("Final approval: approve or cancel submitted payrolls (e.g. a director)")),
        ("payroll.disburse_payroll", gettext_lazy("Final approval of payroll payments: release net salaries and deductions (NSSF, PAYE…) to the receivers' accounts, confirmed with a one-time code")),
        ("payroll.delete_payroll", gettext_lazy("Delete a payroll and its expense records")),
    ]),
    (gettext_lazy("Payment requests"), "send", [
        ("payments.view_all_requests", gettext_lazy("See every payment request and its minutes (e.g. auditors)")),
        ("payments.process_payment", gettext_lazy("Payment initiation (e.g. accountants): pay approved requests with a one-time code, and confirm the receivers' accounts of payroll payments and send them for approval")),
    ]),
    (gettext_lazy("Documents"), "archive", [
        ("documents.manage_library", gettext_lazy("Create and manage folders: add, rename and delete folders, move files between them and delete files (everyone else only uploads)")),
        ("documents.open_all_documents", gettext_lazy("See all files: open and download every file in every folder, confidential ones included (e.g. auditors)")),
        ("documents.approve_access", gettext_lazy("Give file access: receive access requests (in the app and by email) and answer them, and share files and folders with people or departments")),
    ]),
    (gettext_lazy("Chats"), "chat", [
        ("chat.use_chat", gettext_lazy("Use the chat: read and write messages, one to one and in their groups (needed for everything below)")),
        ("chat.create_group", gettext_lazy("Create groups (whoever creates a group manages it)")),
        ("chat.send_voice", gettext_lazy("Send voice notes")),
        ("chat.send_file", gettext_lazy("Send photos and files")),
        ("chat.delete_message", gettext_lazy("Delete their own messages, for everyone in the chat")),
    ]),
    (gettext_lazy("Cash flow"), "trend", [
        ("finance.view_expense", gettext_lazy("View expenses on the cash flow and download them as Excel")),
        ("finance.view_income", gettext_lazy("View money in on the cash flow and download it as Excel")),
        ("finance.add_income", gettext_lazy("Record money in (sales, client payments, grants, loans…)")),
        ("finance.change_income", gettext_lazy("Correct money in records")),
        ("finance.delete_income", gettext_lazy("Delete money in records")),
    ]),
    (gettext_lazy("Budget"), "chart", [
        ("budgets.view_budget", gettext_lazy("See every department's budget: planned, added, used, reserved and left (and download it)")),
        ("budgets.manage_budget", gettext_lazy("Plan budgets: budget periods, and budget items with their planned amounts")),
        ("budgets.adjust_budget", gettext_lazy("Add or reduce funds on a budget item (each change is recorded with its reason)")),
    ]),
    (gettext_lazy("Reports & books"), "chart", [
        ("accounting.view_company_report", gettext_lazy("View the company report (every section, any period) and download it")),
        ("accounting.view_financial_reports", gettext_lazy("View the balance sheet, income statement, trial balance, ledgers and journal entries")),
        ("accounting.manage_books", gettext_lazy("Keep the books: journal entries, opening balances and the chart of accounts")),
    ]),
    (gettext_lazy("Leaves"), "calendar", [
        ("leaves.view_all_leaves", gettext_lazy("See every leave request and every employee's balance (and download them)")),
        ("leaves.manage_leaves", gettext_lazy("HR: verify certificates, adjust balances, record leave for someone and act on any leave request")),
        ("leaves.manage_leave_settings", gettext_lazy("Leave settings: leave types and days, the approval flow and public holidays")),
    ]),
    (gettext_lazy("Assets"), "box", [
        ("assets.view_asset", gettext_lazy("View the asset register, maintenance and history, and download it as Excel")),
        ("assets.add_asset", gettext_lazy("Add assets to the register")),
        ("assets.change_asset", gettext_lazy("Edit assets, assign and take them back, change status, record maintenance and dispose of them")),
        ("assets.delete_asset", gettext_lazy("Delete assets from the register")),
        ("assets.manage_asset_categories", gettext_lazy("Manage asset categories (tag prefixes, useful life)")),
    ]),
    (gettext_lazy("Departments"), "layers", [
        ("employees.view_department", gettext_lazy("View departments")),
        ("employees.add_department", gettext_lazy("Add departments")),
        ("employees.change_department", gettext_lazy("Edit departments")),
        ("employees.delete_department", gettext_lazy("Delete departments")),
    ]),
    (gettext_lazy("Leadership ranks"), "sitemap", [
        ("employees.view_leadershiprank", gettext_lazy("View the leadership ranks")),
        ("employees.add_leadershiprank", gettext_lazy("Add leadership ranks")),
        ("employees.change_leadershiprank", gettext_lazy("Edit leadership ranks (who approves, who heads departments)")),
        ("employees.delete_leadershiprank", gettext_lazy("Delete leadership ranks")),
    ]),
    (gettext_lazy("Company settings"), "building", [
        ("core.change_companysettings", gettext_lazy("Edit company name, logo, motto and contact details")),
    ]),
    (gettext_lazy("Roles & permissions"), "shield", [
        ("accounts.view_role", gettext_lazy("View roles")),
        ("accounts.add_role", gettext_lazy("Add roles")),
        ("accounts.change_role", gettext_lazy("Edit roles and their permissions")),
        ("accounts.delete_role", gettext_lazy("Delete roles")),
    ]),
]

LABELS = {key: label for _group, _icon, perms in CATALOG for key, label in perms}


def catalog_permissions():
    """Permission rows for every catalog entry, keyed by "app_label.codename"."""
    query = Q()
    for key in LABELS:
        app_label, codename = key.split(".", 1)
        query |= Q(content_type__app_label=app_label, codename=codename)
    rows = Permission.objects.filter(query).select_related("content_type")
    return {f"{p.content_type.app_label}.{p.codename}": p for p in rows}


def grantable_by(user):
    """Catalog keys this user may hand to others: only permissions they hold."""
    return {key for key in LABELS if user.is_superuser or user.has_perm(key)}


def role_keys(role):
    return {f"{p.content_type.app_label}.{p.codename}" for p in role.permissions.select_related("content_type")}


def can_assign_role(user, role):
    """A role may be given only by someone who holds all of its permissions."""
    return user.is_superuser or role_keys(role) <= grantable_by(user)
