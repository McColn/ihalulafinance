"""
The sidebar: Dashboard, My space, Employees, Payment requests, Documents, Payroll, Approvals and Settings. Each page
lists the permission needed to see it (None: everyone signed in); pages the
user may not open are hidden, and so is a section with none left. To add a
page or section, extend MENU.

A section is either a group with a submenu ("children") or a single link
("url": a URL name, or a list of (URL name, permission) to use the first the
user may open). Approvals is one page for every final decision (core/approvals.py): a module
that needs one adds its section there. Badges count what waits
(see BADGES); a group shows the total of its badges.
"""
from django.urls import Resolver404, resolve
from django.utils.translation import gettext_lazy

MENU = [
    {
        "key": "dashboard", "label": gettext_lazy("Dashboard"), "icon": "grid", "caption": gettext_lazy("Overview"),
        "url": "dashboard", "perm": None, "match": ("dashboard",),
    },
    {
        "key": "me", "label": gettext_lazy("My space"), "icon": "user", "caption": gettext_lazy("Personal"),
        "children": [
            {"label": gettext_lazy("Notifications"), "icon": "bell", "url": "notifications", "perm": None,
             "match": ("notifications",), "badge": "unread_notifications"},
            {"label": gettext_lazy("My payslips"), "icon": "file", "url": "my_payslips", "perm": None, "match": ("my_payslips",)},
            {"label": gettext_lazy("My assets"), "icon": "box", "url": "my_assets", "perm": None, "check": "holds_assets",
             "match": ("my_assets",)},
            {"label": gettext_lazy("My profile"), "icon": "id-card", "url": "profile", "perm": None, "match": ("profile",)},
        ],
    },
    {
        "key": "chat", "label": gettext_lazy("Chats"), "icon": "chat", "caption": gettext_lazy("Personal"),
        "url": "chat", "perm": "chat.use_chat", "match": ("chat", "chat_open"), "badge": "chat_unread",
    },
    {
        # Apply for leave, approve it along the flow set in Settings, and (HR) follow every balance.
        "key": "leaves", "label": gettext_lazy("Leaves"), "icon": "calendar", "caption": gettext_lazy("Workspace"), "alert": "certs_missing",
        "children": [
            {"label": gettext_lazy("My leaves"), "icon": "calendar", "url": "my_leaves", "perm": None, "alert": "certs_missing",
             "match": ("my_leaves", "leave_detail", "leave_act")},
            {"label": gettext_lazy("Leave approvals"), "icon": "check", "url": "leave_approvals", "perm": None,
             "check": "leave_approver", "badge": "leave_inbox", "match": ("leave_approvals",)},
            {"label": gettext_lazy("Leave calendar"), "icon": "grid", "url": "leave_calendar", "perm": None,
             "match": ("leave_calendar",)},
            {"label": gettext_lazy("All leaves"), "icon": "layers", "url": "leave_list", "perm": "leaves.view_all_leaves",
             "match": ("leave_list", "leave_record")},
            {"label": gettext_lazy("Balances"), "icon": "chart", "url": "leave_balances", "perm": "leaves.view_all_leaves",
             "match": ("leave_balances",)},
            {"label": gettext_lazy("Certificates"), "icon": "file", "url": "leave_certificates", "perm": "leaves.manage_leaves",
             "badge": "certs_to_check", "match": ("leave_certificates",)},
        ],
    },
    {
        # A single link, no submenu: one page lists every request, with tabs.
        "key": "requests", "label": gettext_lazy("Payment requests"), "icon": "send", "caption": gettext_lazy("Requests"),
        "url": "request_list", "perm": None, "badge": "request_inbox",
        # Red: paid requests of yours whose receipt you still have to upload.
        "alert": "receipts_missing",
        "match": ("request_list", "request_inbox", "request_mine", "request_involved", "request_receipts",
                  "request_new",
                  "request_detail", "request_act"),
    },
    {
        "key": "treasury", "label": gettext_lazy("Payment initiation"), "icon": "banknote", "caption": gettext_lazy("Finance"),
        "url": "payment_queue", "perm": "payments.process_payment", "match": ("payment_queue", "payroll_payment"),
        "badge": "awaiting_payment",
    },
    {
        "key": "employees", "label": gettext_lazy("Employees"), "icon": "briefcase", "caption": gettext_lazy("Workspace"),
        "children": [
            {"label": gettext_lazy("All employees"), "icon": "users", "url": "employee_list", "perm": "employees.view_employee",
             "match": ("employee_list", "employee_detail", "employee_add", "employee_edit")},
            {"label": gettext_lazy("Roles & permissions"), "icon": "shield", "url": "role_list", "perm": "accounts.view_role",
             "match": ("role_list", "role_add", "role_edit")},
            {"label": gettext_lazy("Acting leaders (Ag.)"), "icon": "users", "url": "acting_list", "perm": None,
             "check": "acting", "match": ("acting_list", "acting_add", "acting_end")},
        ],
    },
    {
        # Everyone uploads into any folder; other people's files open once access is given.
        "key": "documents", "label": gettext_lazy("Documents"), "icon": "archive", "caption": gettext_lazy("Records"),
        "children": [
            {"label": gettext_lazy("Library"), "icon": "library", "url": "library", "perm": None,
             "match": ("library", "my_files", "library_access", "library_locked", "library_folder", "document_detail",
                       "document_view", "folder_add", "folder_edit", "doc_upload")},
            {"label": gettext_lazy("Access requests"), "icon": "key", "url": "access_list", "perm": None,
             "badge": "access_inbox", "match": ("access_list", "access_detail", "access_act")},
            {"label": gettext_lazy("Granted access"), "icon": "user-plus", "url": "granted_list", "perm": None,
             "match": ("granted_list",)},
        ],
    },
    {
        # Opens the payroll history; "Run payroll" is a button there. Someone who
        # may only run payrolls goes straight to the run page.
        "key": "payroll", "label": gettext_lazy("Payroll"), "icon": "wallet", "caption": gettext_lazy("Finance"),
        "url": [("payroll_list", "payroll.view_payroll"), ("payroll_new", "payroll.add_payroll")],
        "match": ("payroll_list", "payroll_detail", "payroll_new"),
    },
    {
        # Money in and money out (expenses) on one page, plus recording money that comes in.
        "key": "cashflow", "label": gettext_lazy("Cash flow"), "icon": "trend", "caption": gettext_lazy("Finance"),
        "children": [
            {"label": gettext_lazy("Cash flow"), "icon": "chart", "url": "cash_flow", "perm": None, "check": "cash_flow",
             "match": ("cash_flow",)},
            {"label": gettext_lazy("Money in"), "icon": "download", "url": "income_list", "perm": "finance.view_income",
             "match": ("income_list", "income_edit")},
            {"label": gettext_lazy("Expenses"), "icon": "receipt", "url": "expense_list", "perm": "finance.view_expense",
             "match": ("expense_list",)},
            {"label": gettext_lazy("Record money in"), "icon": "plus", "url": "income_collect", "perm": "finance.add_income",
             "match": ("income_add", "income_collect", "income_collection")},
        ],
    },
    {
        # Budgets per department: planned, added, used and left; requests are charged to an item.
        "key": "budget", "label": gettext_lazy("Budget"), "icon": "pie", "caption": gettext_lazy("Finance"),
        "children": [
            {"label": gettext_lazy("Budget tracking"), "icon": "pie", "url": "budget_overview", "perm": None, "check": "budget",
             "badge": "budgets_finished", "match": ("budget_overview", "budget_line", "budget_line_save")},
            {"label": gettext_lazy("Fund additions"), "icon": "plus", "url": "budget_adjustments", "perm": None, "check": "budget",
             "match": ("budget_adjustments",)},
            {"label": gettext_lazy("Budget periods"), "icon": "calendar", "url": "budget_periods", "perm": "budgets.manage_budget",
             "match": ("budget_periods",)},
        ],
    },
    {
        # The books: statements built from every record by accounting/ledger.py, and the company report.
        "key": "reports", "label": gettext_lazy("Reports & books"), "icon": "chart", "caption": gettext_lazy("Finance"),
        "children": [
            {"label": gettext_lazy("Company report"), "icon": "grid", "url": "company_report",
             "perm": "accounting.view_company_report", "match": ("company_report",)},
            {"label": gettext_lazy("Balance sheet"), "icon": "layers", "url": "balance_sheet",
             "perm": "accounting.view_financial_reports", "match": ("balance_sheet", "opening_balances")},
            {"label": gettext_lazy("Income statement"), "icon": "trend", "url": "income_statement",
             "perm": "accounting.view_financial_reports", "match": ("income_statement",)},
            {"label": gettext_lazy("Trial balance"), "icon": "sliders", "url": "trial_balance",
             "perm": "accounting.view_financial_reports", "match": ("trial_balance",)},
            {"label": gettext_lazy("Accounts & ledger"), "icon": "library", "url": "account_list",
             "perm": "accounting.view_financial_reports", "match": ("account_list", "account_ledger")},
            {"label": gettext_lazy("Journal entries"), "icon": "note", "url": "journal_list",
             "perm": "accounting.view_financial_reports", "match": ("journal_list", "journal_new", "journal_detail")},
        ],
    },
    {
        # One page for every final decision (payment requests, payroll payments, payrolls).
        "key": "approvals", "label": gettext_lazy("Approvals"), "icon": "shield", "caption": gettext_lazy("Decisions"),
        "url": "approvals", "perm": None, "check": "approver", "badge": "approvals_new",
        "match": ("approvals", "payment_confirm"),
    },
    {
        # The asset register: what the company owns, who holds it, maintenance and value.
        "key": "assets", "label": gettext_lazy("Assets"), "icon": "box", "caption": gettext_lazy("Operations"),
        "children": [
            {"label": gettext_lazy("Asset register"), "icon": "layers", "url": "asset_list", "perm": "assets.view_asset",
             "match": ("asset_list", "asset_detail", "asset_edit", "asset_act")},
            {"label": gettext_lazy("Add asset"), "icon": "plus", "url": "asset_add", "perm": "assets.add_asset",
             "match": ("asset_add",)},
            {"label": gettext_lazy("Maintenance"), "icon": "tool", "url": "maintenance_list", "perm": "assets.view_asset",
             "badge": "assets_attention", "match": ("maintenance_list",)},
            {"label": gettext_lazy("Categories"), "icon": "tag", "url": "asset_categories", "perm": "assets.manage_asset_categories",
             "match": ("asset_categories",)},
        ],
    },
    {
        "key": "settings", "label": gettext_lazy("Settings"), "icon": "settings", "caption": gettext_lazy("Configuration"),
        "children": [
            {"label": gettext_lazy("Departments"), "icon": "layers", "url": "department_list", "perm": "employees.view_department",
             "match": ("department_list", "department_add", "department_edit")},
            {"label": gettext_lazy("Leadership ranks"), "icon": "sitemap", "url": "rank_list", "perm": "employees.view_leadershiprank",
             "match": ("rank_list", "rank_add", "rank_edit")},
            {"label": gettext_lazy("Leave settings"), "icon": "calendar", "url": "leave_settings",
             "perm": "leaves.manage_leave_settings", "match": ("leave_settings",)},
            {"label": gettext_lazy("Company settings"), "icon": "building", "url": "company_settings",
             "perm": "core.change_companysettings", "match": ("company_settings",)},
        ],
    },
]


def _approvals_new(user):
    from .approvals import count_new
    return count_new(user)


def _unread_notifications(user):
    from .notify import unread_count
    return unread_count(user)


def _request_inbox(user):
    from payments.models import PaymentRequest
    from employees.ranks import desk_ids
    return PaymentRequest.objects.filter(holder_id__in=desk_ids(user),
                                         status=PaymentRequest.Status.IN_REVIEW).count()


def _awaiting_payment(user):
    """Approved payment requests to pay, and payroll payments whose accounts are to be confirmed."""
    from payments.models import PaymentRequest
    from payroll.models import PayrollPayment
    return (PaymentRequest.objects.filter(status__in=[PaymentRequest.Status.APPROVED, PaymentRequest.Status.READY]).count()
            + PayrollPayment.objects.filter(status=PayrollPayment.Status.WAITING).count())


def _receipts_missing(user):
    from payments.services import receipts_missing
    return receipts_missing(user).count()


def _assets_attention(user):
    """Services overdue or due soon (warranties and insurance show on the page)."""
    from assets.services import maintenance_due
    return maintenance_due().count()


def _leave_inbox(user):
    from leaves.services import inbox
    return len(inbox(user))


def _certs_missing(user):
    from leaves.services import certificates_to_upload
    return certificates_to_upload(user).count()


def _certs_to_check(user):
    from leaves.services import certificates_to_check
    return certificates_to_check().exclude(employee=user).count()


def _access_inbox(user):
    from documents.services import access_inbox
    return access_inbox(user).count()


# Counts shown next to menu entries: name -> function(user) returning a number.
def _budgets_finished(user):
    """Items of the open period with nothing left, for those who can add funds."""
    if not user.has_perm("budgets.adjust_budget"):
        return 0
    from budgets.services import open_period, with_figures
    period = open_period()
    if period is None:
        return 0
    return sum(1 for line in with_figures(period.lines.all()) if line.available <= 0)


def _chat_unread(user):
    from chat.services import unread_total
    return unread_total(user)


BADGES = {
    "chat_unread": _chat_unread,
    "approvals_new": _approvals_new,
    "unread_notifications": _unread_notifications,
    "request_inbox": _request_inbox,
    "awaiting_payment": _awaiting_payment,
    "receipts_missing": _receipts_missing,
    "assets_attention": _assets_attention,
    "leave_inbox": _leave_inbox,
    "certs_missing": _certs_missing,
    "certs_to_check": _certs_to_check,
    "budgets_finished": _budgets_finished,
    "access_inbox": _access_inbox,
}


def _sees_acting(user):
    from employees.models import ActingAssignment
    from employees.views import can_manage_acting
    return can_manage_acting(user) or ActingAssignment.objects.filter(acting=user).exists()


# Extra conditions for menu entries ("check"): name -> function(user) -> bool.
def _approver(user):
    from .approvals import can_open
    return can_open(user)


def _sees_cash_flow(user):
    from finance.cashflow import can_view
    return can_view(user)


def _holds_assets(user):
    from assets.services import held_by
    return held_by(user).exists()


def _leave_approver(user):
    """Anyone who can be on a leave approval: a supervisor, a head, a leader, HR, or named in the flow."""
    from leaves.services import could_approve
    return could_approve(user)


def _sees_budget(user):
    from budgets.services import can_open_budget
    return can_open_budget(user)


CHECKS = {"budget": _sees_budget, "holds_assets": _holds_assets, "leave_approver": _leave_approver, "acting": _sees_acting, "approver": _approver, "cash_flow": _sees_cash_flow}


def _badge(name, user):
    return (BADGES[name](user) or None) if name in BADGES else None


def build_menu(request):
    try:
        match = resolve(request.path_info)
        current = match.url_name
    except Resolver404:
        current = None
    else:
        # Your own profile belongs to "My space", not to the employee list.
        if current == "employee_detail" and str(match.kwargs.get("pk")) == str(request.user.pk):
            current = "profile"
    menu = []
    for group in MENU:
        if "url" in group:  # a plain link without a submenu
            options = group["url"] if isinstance(group["url"], (list, tuple)) else [(group["url"], group.get("perm"))]
            url = next((u for u, perm in options if perm is None or request.user.has_perm(perm)), None)
            if url and group.get("check") and not CHECKS[group["check"]](request.user):
                url = None
            if url:
                menu.append({"key": group["key"], "label": group["label"], "icon": group["icon"],
                             "caption": group["caption"], "url": url, "link": True, "children": [],
                             "active": current in group["match"], "badge": _badge(group.get("badge"), request.user),
                             "alert": _badge(group.get("alert"), request.user)})
            continue
        children = [
            {"label": c["label"], "icon": c["icon"], "url": c["url"], "active": current in c["match"],
             "badge": _badge(c.get("badge"), request.user), "alert": _badge(c.get("alert"), request.user)}
            for c in group["children"]
            if (c["perm"] is None or request.user.has_perm(c["perm"]))
            and (not c.get("check") or CHECKS[c["check"]](request.user))
        ]
        if children:
            menu.append({"key": group["key"], "label": group["label"], "icon": group["icon"],
                         "caption": group["caption"], "children": children,
                         "active": any(c["active"] for c in children),
                         "badge": sum(c["badge"] or 0 for c in children) or None,
                         "alert": _badge(group.get("alert"), request.user)})
    return menu