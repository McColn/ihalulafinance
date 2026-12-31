"""The chat becomes something a role gives. Everyone could use it until now, so nobody loses it:
every existing role receives the chat permissions, and active employees without a role receive
a new role that holds only these. Both can be changed afterwards under Roles & permissions."""
from django.contrib.auth.management import create_permissions
from django.db import migrations

CODENAMES = ["use_chat", "create_group", "send_voice", "send_file", "delete_message"]
ROLE = "Chat user"


def grant(apps, schema_editor):
    config = apps.get_app_config("chat")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)
    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")
    Employee = apps.get_model("employees", "Employee")
    perms = list(Permission.objects.filter(content_type__app_label="chat", codename__in=CODENAMES))
    for group in Group.objects.all():
        group.permissions.add(*perms)
    without = list(Employee.objects.filter(is_active=True, is_superuser=False, groups__isnull=True))
    if without:
        role, _ = Group.objects.get_or_create(name=ROLE)
        role.permissions.add(*perms)
        for person in without:
            person.groups.add(role)


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="conversation",
            options={"permissions": [
                ("use_chat", "Can use the chat"), ("create_group", "Can create chat groups"),
                ("send_voice", "Can send voice notes"), ("send_file", "Can send photos and files in chats"),
                ("delete_message", "Can delete own chat messages")]},
        ),
        migrations.RunPython(grant, migrations.RunPython.noop),
    ]
