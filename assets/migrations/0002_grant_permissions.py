"""Start the asset register with sensible access: those who see the expenses may see the
register; payment officers (accountants) keep it. Change it per role afterwards."""
from django.contrib.auth.management import create_permissions
from django.db import migrations


def grant(apps, schema_editor):
    config = apps.get_app_config("assets")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)
    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")

    def perm(app, codename):
        return Permission.objects.filter(content_type__app_label=app, codename=codename).first()

    rules = [
        (perm("finance", "view_expense"), ["view_asset"]),
        (perm("payments", "process_payment"), ["view_asset", "add_asset", "change_asset", "delete_asset",
                                               "manage_asset_categories"]),
    ]
    for holder, codenames in rules:
        if holder is None:
            continue
        given = [p for p in (perm("assets", c) for c in codenames) if p]
        for group in Group.objects.filter(permissions=holder):
            group.permissions.add(*given)


class Migration(migrations.Migration):
    dependencies = [
        ("assets", "0001_initial"),
        ("finance", "0004_grant_money_in"),
        ("payments", "0007_receipt_after_payment"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
