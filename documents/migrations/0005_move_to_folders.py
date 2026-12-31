"""From the approval flow to folders.

* Uploads still under review or awaiting filing become files in their uploader's
  personal folder (created, named after them); so do approved files never filed.
* What the librarian's rules shared (everyone, roles, departments, department
  heads, named people) becomes personal access for the people it covered then.
* Whoever could file documents (librarians) may now decide access requests.
"""
from django.contrib.auth.management import create_permissions
from django.db import migrations


def full_name(user):
    return " ".join(x for x in (user.first_name, user.last_name) if x).strip() or user.email


def forwards(apps, schema_editor):
    Folder = apps.get_model("documents", "Folder")
    Document = apps.get_model("documents", "Document")
    DocumentRequest = apps.get_model("documents", "DocumentRequest")
    DocumentEvent = apps.get_model("documents", "DocumentEvent")
    DocumentGrant = apps.get_model("documents", "DocumentGrant")
    Employee = apps.get_model("employees", "Employee")
    Department = apps.get_model("employees", "Department")
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    def personal(user):
        folder = Folder.objects.filter(owner=user).first()
        if folder is None:
            folder = Folder.objects.create(name=full_name(user), owner=user, created_by=user)
        return folder

    unsorted = []

    def no_owner():
        if not unsorted:
            unsorted.append(Folder.objects.get_or_create(name="Unsorted", parent=None, owner=None)[0])
        return unsorted[0]

    # 1. Uploads that never reached the library.
    for req in DocumentRequest.objects.filter(status__in=["in_review", "approved"]):
        if Document.objects.filter(request=req).exists():
            continue
        doc = Document.objects.create(
            request=req, title=req.title, category=req.category, description=req.description,
            confidentiality=req.confidentiality, file=req.file.name, original_name=req.original_name, size=req.size,
            department_id=req.department_id, uploaded_by_id=req.uploaded_by_id)
        DocumentEvent.objects.create(document=doc, user_id=req.uploaded_by_id, action="uploaded",
                                     note="Moved from the old approval flow")
    # 2. Files without a folder.
    for doc in Document.objects.filter(folder__isnull=True):
        doc.folder = personal(doc.uploaded_by) if doc.uploaded_by_id else no_owner()
        doc.save(update_fields=["folder"])

    # 3. Sharing rules -> personal access.
    active = Employee.objects.filter(is_active=True)
    for doc in Document.objects.all():
        people = set()
        if doc.open_to_all and doc.confidentiality == "general":
            people |= set(active.values_list("pk", flat=True))
        people |= set(doc.people.values_list("pk", flat=True))
        for group in doc.roles.all():
            people |= set(active.filter(groups=group).values_list("pk", flat=True))
        for dept in doc.departments.all():
            people |= set(active.filter(department=dept).values_list("pk", flat=True))
        for dept in doc.led_departments.all():
            if dept.head_id:
                people.add(dept.head_id)
        people.discard(doc.uploaded_by_id)
        for pk in people:
            DocumentGrant.objects.get_or_create(document=doc, user_id=pk, defaults={
                "can_open": True, "can_download": doc.confidentiality == "general"})

    # 4. Librarians decide access requests.
    config = apps.get_app_config("documents")
    config.models_module = True
    create_permissions(config, apps=apps, verbosity=0)
    librarian = Permission.objects.filter(content_type__app_label="documents", codename="manage_library").first()
    approve = Permission.objects.filter(content_type__app_label="documents", codename="approve_access").first()
    if librarian and approve:
        for group in Group.objects.filter(permissions=librarian):
            group.permissions.add(approve)
        for user in Employee.objects.filter(user_permissions=librarian):
            user.user_permissions.add(approve)


class Migration(migrations.Migration):

    dependencies = [
        ('documents', '0004_personal_folders'),
        ('employees', '0009_employee_language'),
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
