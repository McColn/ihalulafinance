"""Common leave types (as in the Employment and Labour Relations Act, Tanzania), a default
approval flow and the public holidays, so leaves work from the start. Everything can be
changed in Settings -> Leave settings. HR roles get the leave permissions."""
from datetime import date

from django.contrib.auth.management import create_permissions
from django.db import migrations

TYPES = [
    # name, code, color, days/year, count, paid, certificate, for, carry, max, notice, backdated, description
    ("Annual leave", "AL", "green", 28, "calendar", True, False, "", 7, None, 7, False,
     "28 consecutive days a year, with pay."),
    ("Sick leave", "SL", "rose", 126, "calendar", True, True, "", 0, None, 0, True,
     "126 days in a leave cycle (63 on full pay, 63 on half pay). Needs a medical certificate."),
    ("Maternity leave", "ML", "violet", 84, "calendar", True, True, "female", 0, 100, 0, False,
     "84 days (100 for more than one child). Needs a medical certificate."),
    ("Paternity leave", "PL", "blue", 3, "working", True, False, "male", 0, None, 0, True,
     "3 days, within 7 days of the birth."),
    ("Compassionate leave", "CL", "slate", 4, "working", True, False, "", 0, None, 0, True,
     "4 days for the death or illness of a close family member."),
    ("Study leave", "STL", "teal", 10, "working", True, False, "", 0, None, 14, False,
     "Exams and study, as agreed with the employer."),
    ("Unpaid leave", "UL", "amber", None, "working", False, False, "", 0, None, 7, False,
     "No limit; not paid."),
]

HOLIDAYS = [  # same date every year
    (1, 1, "New Year's Day"), (1, 12, "Zanzibar Revolution Day"), (4, 7, "Karume Day"), (4, 26, "Union Day"),
    (5, 1, "Workers' Day"), (7, 7, "Saba Saba"), (8, 8, "Nane Nane (Farmers' Day)"),
    (10, 14, "Mwalimu Nyerere Day"), (12, 9, "Independence Day"), (12, 25, "Christmas Day"),
    (12, 26, "Boxing Day"),
]
MOVING = [  # dates that change each year (add Eid when announced)
    (date(2026, 4, 3), "Good Friday"), (date(2026, 4, 6), "Easter Monday"),
    (date(2027, 3, 26), "Good Friday"), (date(2027, 3, 29), "Easter Monday"),
]


def seed(apps, schema_editor):
    LeaveType = apps.get_model("leaves", "LeaveType")
    LeaveFlowStep = apps.get_model("leaves", "LeaveFlowStep")
    PublicHoliday = apps.get_model("leaves", "PublicHoliday")
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    for order, (name, code, color, days, count, paid, cert, who, carry, most, notice, back, desc) in enumerate(TYPES):
        LeaveType.objects.get_or_create(code=code, defaults=dict(
            name=name, color=color, days_per_year=days, count=count, paid=paid, needs_certificate=cert,
            certificate_label="Medical certificate", available_to=who, carry_over=carry, max_per_request=most,
            notice_days=notice, allow_backdated=back, order=order, description=desc))

    if not LeaveFlowStep.objects.exists():
        LeaveFlowStep.objects.create(order=1, kind="supervisor", label="Supervisor")
        LeaveFlowStep.objects.create(order=2, kind="head", label="Head of department")
        hr = Group.objects.filter(name__in=["HR Manager", "HR", "Human Resources"]).first()
        if hr:
            LeaveFlowStep.objects.create(order=3, kind="role", role=hr, label="HR")

    if not PublicHoliday.objects.exists():
        for month, day, name in HOLIDAYS:
            PublicHoliday.objects.create(date=date(2026, month, day), name=name, every_year=True)
        for day, name in MOVING:
            PublicHoliday.objects.create(date=day, name=name, every_year=False)

    config = apps.get_app_config("leaves")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)

    def perm(app, codename):
        return Permission.objects.filter(content_type__app_label=app, codename=codename).first()

    rules = [  # who already had…  -> gets
        (perm("employees", "add_employee"), ["view_all_leaves", "manage_leaves", "manage_leave_settings"]),  # HR
        (perm("payroll", "approve_payroll"), ["view_all_leaves"]),  # Directors
    ]
    for holder, codenames in rules:
        if holder is None:
            continue
        given = [p for p in (perm("leaves", c) for c in codenames) if p]
        for group in Group.objects.filter(permissions=holder):
            group.permissions.add(*given)


class Migration(migrations.Migration):
    dependencies = [
        ("leaves", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("employees", "0008_salary_payment_account"),
        ("payroll", "0005_payment_cancel_label"),
    ]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
