"""Give the budget rights to the roles that already handle money: payment officers
(accountants) plan and adjust budgets; those who see expenses or approve payroll see them."""
from django.contrib.auth.management import create_permissions
from django.db import migrations


def grant(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    config = apps.get_app_config("budgets")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)

    def perm(app, codename):
        return Permission.objects.filter(content_type__app_label=app, codename=codename).first()

    rules = [
        (perm("finance", "view_expense"), ["view_budget"]),
        (perm("payroll", "approve_payroll"), ["view_budget"]),
        (perm("payments", "process_payment"), ["view_budget", "manage_budget", "adjust_budget"]),
    ]
    for holder, codenames in rules:
        if holder is None:
            continue
        given = [p for p in (perm("budgets", c) for c in codenames) if p]
        for group in Group.objects.filter(permissions=holder):
            group.permissions.add(*given)


class Migration(migrations.Migration):
    dependencies = [
        ("budgets", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("finance", "0005_alter_income_category"),
        ("payroll", "0005_payment_cancel_label"),
        ("payments", "0008_paymentrequest_budget_line"),
    ]

    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
