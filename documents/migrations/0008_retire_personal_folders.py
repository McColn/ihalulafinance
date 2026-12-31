"""No more folders named after each person.

* A personal folder with nothing in it (no file, subfolder, access or request) is removed.
* The others become ordinary folders, gathered in one top folder, "Staff files". No file
  is lost, and the person keeps access to what is in theirs.
"""
from django.db import migrations


def free_name(Folder, parent, wanted):
    name, n = wanted[:120], 2
    while Folder.objects.filter(parent=parent, name__iexact=name).exists():
        name, n = f"{wanted[:110]} ({n})", n + 1
    return name


def forwards(apps, schema_editor):
    Folder = apps.get_model("documents", "Folder")
    Document = apps.get_model("documents", "Document")
    DocumentGrant = apps.get_model("documents", "DocumentGrant")
    AccessRequest = apps.get_model("documents", "AccessRequest")

    top = None
    for folder in list(Folder.objects.filter(owner__isnull=False).order_by("pk")):
        used = any(model.objects.filter(**{field: folder}).exists() for model, field in (
            (Document, "folder"), (Folder, "parent"), (DocumentGrant, "folder"), (AccessRequest, "folder")))
        if not used:
            folder.delete()
            continue
        if top is None:  # always a new folder: access given on an existing one must not spread to these files
            top = Folder.objects.create(name=free_name(Folder, None, "Staff files"), color="slate",
                                        description="Files from the former staff folders")
        DocumentGrant.objects.update_or_create(
            folder=folder, document=None, user_id=folder.owner_id,
            defaults={"can_open": True, "can_download": True, "expires_on": None})
        folder.name = free_name(Folder, top, folder.name)
        folder.parent, folder.owner = top, None
        folder.save()


class Migration(migrations.Migration):

    dependencies = [('documents', '0007_shared_access')]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
