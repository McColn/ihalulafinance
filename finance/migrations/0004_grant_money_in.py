"""Existing roles keep working with the cash flow: who could see expenses may also see
money in; payment officers (accountants) may record, correct and delete it.
Each can be changed per role afterwards."""
from django.contrib.auth.management import create_permissions
from django.db import migrations


def grant(apps, schema_editor):
    config = apps.get_app_config("finance")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)
    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")

    def perm(app, codename):
        return Permission.objects.filter(content_type__app_label=app, codename=codename).first()

    rules = [
        (perm("finance", "view_expense"), ["view_income"]),
        (perm("payments", "process_payment"), ["view_income", "add_income", "change_income", "delete_income"]),
    ]
    for holder, codenames in rules:
        if holder is None:
            continue
        given = [p for p in (perm("finance", c) for c in codenames) if p]
        for group in Group.objects.filter(permissions=holder):
            group.permissions.add(*given)


class Migration(migrations.Migration):
    dependencies = [
        ("finance", "0003_money_in"),
        ("payments", "0006_prepare_then_pay"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
