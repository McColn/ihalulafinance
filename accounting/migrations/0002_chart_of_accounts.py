"""A standard chart of accounts (the system posts to the ones with a key), and who gets the
new permissions: finance viewers and directors see the reports; whoever pays (the
accountant) keeps the books."""
from django.contrib.auth.management import create_permissions
from django.db import migrations

# code, name, type, section, key, description
CHART = [
    ("1000", "Cash on hand", "asset", "current_asset", "cash", "Petty cash and cash received."),
    ("1010", "Bank accounts", "asset", "current_asset", "bank", "Bank transfers and cheques."),
    ("1020", "Mobile money", "asset", "current_asset", "mobile", "M-Pesa, Tigo Pesa, Airtel Money…"),
    ("1100", "Accounts receivable", "asset", "current_asset", "receivable", "Money customers owe the company."),
    ("1200", "Prepayments & deposits", "asset", "current_asset", None, "Rent paid in advance, deposits."),
    ("1500", "Property & equipment (at cost)", "asset", "non_current_asset", "ppe", "From the asset register."),
    ("1590", "Accumulated depreciation", "asset", "non_current_asset", "acc_dep",
     "Depreciation of the asset register (a negative asset)."),
    ("2000", "Accounts payable", "liability", "current_liability", "payable", "Bills received and not yet paid."),
    ("2100", "Taxes & statutory payable", "liability", "current_liability", None, "PAYE, NSSF, SDL… owed."),
    ("2200", "Accrued expenses", "liability", "current_liability", None, "Costs incurred, not yet billed."),
    ("2500", "Loans", "liability", "non_current_liability", "loans", "Loans received (money in: loan)."),
    ("3000", "Owner's capital", "equity", "equity", "capital", "Capital from owners (money in: capital)."),
    ("3010", "Opening balance equity", "equity", "equity", "opening_equity",
     "The other side of opening balances and of assets entered without a purchase payment."),
    ("3100", "Retained earnings", "equity", "equity", "retained", "Profits of earlier years."),
    ("3200", "Drawings & dividends", "equity", "equity", None, "Paid out to owners."),
    ("4000", "Sales", "income", "operating_income", "sales", ""),
    ("4010", "Service fees", "income", "operating_income", "fees", ""),
    ("4020", "Contract & project income", "income", "operating_income", "contract", ""),
    ("4030", "Grants & donations", "income", "other_income", "grants", ""),
    ("4040", "Interest income", "income", "other_income", "interest", ""),
    ("4090", "Other income", "income", "other_income", "other_income", "Including refunds received."),
    ("4900", "Gain / (loss) on disposal of assets", "income", "other_income", "disposals",
     "Money from assets sold, less their book value."),
    ("5000", "Salaries & wages", "expense", "payroll", "salaries",
     "Gross pay: take-home pay plus what is deducted from employees (PAYE, NSSF, NHIF, HESLB…)."),
    ("5010", "Employer payroll contributions", "expense", "payroll", "employer_contributions",
     "NSSF and NHIF employer shares, SDL, WCF."),
    ("5100", "Office supplies", "expense", "operating_expense", "supplies", ""),
    ("5110", "Services", "expense", "operating_expense", "services", ""),
    ("5120", "Travel & allowances", "expense", "operating_expense", "travel", ""),
    ("5130", "Utilities", "expense", "operating_expense", "utilities", ""),
    ("5140", "Repairs & maintenance", "expense", "operating_expense", "maintenance", ""),
    ("5150", "Equipment (not capitalised)", "expense", "operating_expense", "equipment_expense",
     "Equipment bought but not in the asset register."),
    ("5160", "Taxes & statutory fees", "expense", "operating_expense", "taxes", "Paid outside a payroll."),
    ("5170", "Bank charges", "expense", "operating_expense", None, ""),
    ("5190", "Other expenses", "expense", "other_expense", "other_expense", ""),
    ("5200", "Depreciation", "expense", "depreciation", "depreciation", "Of the asset register, year by year."),
]


def seed(apps, schema_editor):
    Account = apps.get_model("accounting", "Account")
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    for code, name, type_, section, key, description in CHART:
        Account.objects.update_or_create(code=code, defaults={"name": name, "type": type_, "section": section,
                                                              "key": key, "description": description})

    config = apps.get_app_config("accounting")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)

    def perm(app, codename):
        return Permission.objects.filter(content_type__app_label=app, codename=codename).first()

    rules = [
        (perm("finance", "view_expense"), ["view_financial_reports", "view_company_report"]),
        (perm("payroll", "approve_payroll"), ["view_financial_reports", "view_company_report"]),
        (perm("payments", "process_payment"), ["view_financial_reports", "view_company_report", "manage_books"]),
    ]
    for holder, codenames in rules:
        if holder is None:
            continue
        given = [p for p in (perm("accounting", c) for c in codenames) if p]
        for group in Group.objects.filter(permissions=holder):
            group.permissions.add(*given)


class Migration(migrations.Migration):
    dependencies = [
        ("accounting", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("finance", "0005_alter_income_category"),
        ("payroll", "0005_payment_cancel_label"),
        ("payments", "0007_receipt_after_payment"),
    ]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
