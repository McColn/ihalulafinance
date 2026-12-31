"""Roles that could give a payroll its final approval may also release its payments,
so existing directors keep working. It can be taken away per role afterwards."""
from django.contrib.auth.management import create_permissions
from django.db import migrations


def grant(apps, schema_editor):
    config = apps.get_app_config("payroll")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)
    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")
    approve = Permission.objects.filter(content_type__app_label="payroll", codename="approve_payroll").first()
    disburse = Permission.objects.filter(content_type__app_label="payroll", codename="disburse_payroll").first()
    if approve and disburse:
        for group in Group.objects.filter(permissions=approve):
            group.permissions.add(disburse)


class Migration(migrations.Migration):
    dependencies = [
        ("payroll", "0003_payroll_payments"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
