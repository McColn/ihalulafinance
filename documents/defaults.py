"""The standard library structure, added on request (never changes what is there)."""
STANDARD_FOLDERS = [
    ("Administration", "slate", "Office administration, notices and general correspondence", [
        ("Correspondence", "Letters in and out"),
        ("Notices & circulars", "Announcements to staff"),
    ]),
    ("Board & management", "indigo", "Board papers, resolutions and management meetings", [
        ("Minutes", "Signed minutes of meetings"),
        ("Resolutions", "Board and management resolutions"),
    ]),
    ("Finance", "green", "Budgets, financial statements and audit", [
        ("Budgets", ""),
        ("Financial statements", ""),
        ("Audit reports", ""),
    ]),
    ("Human resources", "orange", "Staff policies and personnel records", [
        ("Policies", "Leave, conduct, recruitment and other HR policies"),
        ("Personnel records", "Contracts, appointments and staff files"),
    ]),
    ("Legal & contracts", "violet", "Agreements, licences and legal documents", [
        ("Contracts & agreements", ""),
        ("Licences & certificates", ""),
    ]),
    ("Policies & procedures", "blue", "Company-wide policies, manuals and SOPs", []),
    ("Reports", "teal", "Periodic and project reports", []),
]

LIBRARIAN_ROLE = "Librarian"


def seed_folders(user=None):
    """Add any missing standard folder; returns how many were added."""
    from .models import Folder
    added = 0
    for name, color, description, children in STANDARD_FOLDERS:
        top = Folder.objects.filter(parent__isnull=True, name__iexact=name).first()
        if top is None:
            top = Folder.objects.create(name=name, color=color, description=description, created_by=user)
            added += 1
        for child, note in children:
            if not Folder.objects.filter(parent=top, name__iexact=child).exists():
                Folder.objects.create(name=child, parent=top, color=color, description=note, created_by=user)
                added += 1
    return added


def seed_librarian_role():
    """A "Librarian" role holding the library permissions (created once, never changed)."""
    from django.contrib.auth.models import Group, Permission
    role, created = Group.objects.get_or_create(name=LIBRARIAN_ROLE)
    if created:
        perms = Permission.objects.filter(content_type__app_label="documents",
                                          codename__in=["manage_library", "open_all_documents", "approve_access"])
        role.permissions.add(*perms)
    return created
