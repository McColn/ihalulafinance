"""
Who may do what with folders and files.

Folders
    People allowed to manage folders ("documents.manage_library") create, rename and
    delete them, and move files between them. Nobody gets a folder automatically.
    Everyone uploads into any folder.

Seeing and opening
    Everyone sees every folder and every file name. A file opens (and downloads,
    unless confidential) for:
      * the person who uploaded it;
      * people allowed to see every file ("documents.open_all_documents");
      * the people on the payment request a receipt belongs to;
      * people given access, by name or through their department: on the file, or on
        a folder it is in.
    Confidential files are opened inside the app only, watermarked, never downloaded.

Giving access (people holding "documents.approve_access")
    On request: anyone may ask to open and/or download a file they cannot; a whole folder
    cannot be asked for. The approvers are notified and emailed; they grant opening, downloading or
    both, possibly until a date, or decline with a reason.
    Directly: approvers share a file or a folder with chosen people or departments.
    Nobody gives access to themselves, not even through their own department.
"""
import logging
import os

from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage, get_connection
from django.db import transaction
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext

from core.dates import local_date
from core.models import CompanySettings
from core.notify import notify
from employees.models import Department, Employee

from .models import AccessRequest, Confidentiality, Document, DocumentEvent, DocumentGrant, Folder, Want

log_errors = logging.getLogger(__name__)

MANAGE = "documents.manage_library"
SEE_ALL = "documents.open_all_documents"
APPROVE = "documents.approve_access"

AStatus = AccessRequest.Status


class NotAllowed(Exception):
    pass


# ================================================================ people
def holders_of(codename):
    perm = Permission.objects.filter(content_type__app_label="documents", codename=codename).first()
    query = Q(is_superuser=True)
    if perm:
        query |= Q(groups__permissions=perm) | Q(user_permissions=perm)
    return Employee.objects.filter(query, is_active=True).distinct()


def approvers():
    return holders_of("approve_access")


def can_manage(user):
    return user.is_authenticated and user.has_perm(MANAGE)


def sees_everything(user):
    return user.is_authenticated and user.has_perm(SEE_ALL)


def can_approve(user):
    return user.is_authenticated and user.has_perm(APPROVE)


def department_ids(user):
    """The departments this person belongs to: their own and any they head."""
    ids = set(Department.objects.filter(head=user).values_list("pk", flat=True))
    if user.department_id:
        ids.add(user.department_id)
    return ids


# ================================================================ the tree
def folder_tree(folders=None):
    """[(folder, depth)] in tree order."""
    folders = list(Folder.objects.all()) if folders is None else folders
    kids = {}
    for f in folders:
        kids.setdefault(f.parent_id, []).append(f)
    out = []

    def walk(parent_id, depth, seen):
        for f in sorted(kids.get(parent_id, []), key=lambda x: x.name.lower()):
            if f.pk in seen:
                continue
            out.append((f, depth))
            walk(f.pk, depth + 1, seen | {f.pk})
    walk(None, 0, frozenset())
    return out


def descendant_ids(folder, folders=None):
    folders = list(Folder.objects.all()) if folders is None else folders
    kids = {}
    for f in folders:
        kids.setdefault(f.parent_id, []).append(f.pk)
    out, stack = set(), [folder.pk]
    while stack:
        pk = stack.pop()
        for child in kids.get(pk, []):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


# ================================================================ access
def grants_for(user):
    """Access given to this person, by name or through their department (expired included)."""
    return DocumentGrant.objects.filter(Q(user=user) | Q(department_id__in=department_ids(user)))


def _active_grants(user):
    return grants_for(user).filter(Q(expires_on__isnull=True) | Q(expires_on__gte=timezone.localdate()))


def _granted_folders(user, field, folders=None):
    """Folders (and everything below them) this person was given access to."""
    roots = set(_active_grants(user).filter(document__isnull=True, **{field: True}).values_list("folder_id", flat=True))
    if not roots:
        return set()
    folders = list(Folder.objects.all()) if folders is None else folders
    ids = set(roots)
    for f in folders:
        if f.pk in roots:
            ids |= descendant_ids(f, folders)
    return ids


def _base_q(user):
    return Q(uploaded_by=user) | Q(payment_request__participants=user)


def _granted_q(user, field, folders=None):
    """Files covered by an active grant: on the file itself, or on a folder it is in."""
    files = _active_grants(user).filter(document__isnull=False, **{field: True}).values("document_id")
    cond = Q(pk__in=files)
    granted = _granted_folders(user, field, folders)
    if granted:
        cond |= Q(folder_id__in=granted)
    return cond


def open_q(user, folders=None):
    return _base_q(user) | _granted_q(user, "can_open", folders)


def download_q(user, folders=None):
    return Q(confidentiality=Confidentiality.GENERAL) & (_base_q(user) | _granted_q(user, "can_download", folders))


def openable(user):
    qs = Document.objects.all()
    return qs if sees_everything(user) else qs.filter(open_q(user)).distinct()


def downloadable(user):
    qs = Document.objects.filter(confidentiality=Confidentiality.GENERAL)
    return qs if sees_everything(user) else qs.filter(download_q(user)).distinct()


def can_open(user, doc):
    if sees_everything(user):
        return True
    return Document.objects.filter(open_q(user), pk=doc.pk).exists()


def can_download(user, doc):
    if doc.is_confidential:
        return False
    if sees_everything(user):
        return True
    return Document.objects.filter(download_q(user), pk=doc.pk).exists()


def folder_access(user, folders=None):
    """{folder id: "all" | "full" | "some" | "none"} for every folder.

    all: they see every file; full: a grant covers the folder;
    some: they may open at least one file in it; none: locked."""
    folders = list(Folder.objects.all()) if folders is None else folders
    if sees_everything(user):
        return {f.pk: "all" for f in folders}
    granted = _granted_folders(user, "can_open", folders)
    some = set(Document.objects.filter(open_q(user, folders)).values_list("folder_id", flat=True))
    out = {}
    for f in folders:
        if f.pk in granted:
            out[f.pk] = "full"
        elif f.pk in some:
            out[f.pk] = "some"
        else:
            out[f.pk] = "none"
    return out


def missing_access(user, target):
    """What this person still lacks on a file or a folder: "open", "download", "both" or ""."""
    if isinstance(target, Folder):
        if sees_everything(user):
            return ""
        o = target.pk in _granted_folders(user, "can_open")
        d = target.pk in _granted_folders(user, "can_download")
    else:
        o = can_open(user, target)
        d = True if target.is_confidential else can_download(user, target)
    if o and d:
        return ""
    return "both" if not o and not d else ("download" if o else "open")


def log(doc, user, action, note=""):
    DocumentEvent.objects.create(document=doc, user=user, action=action, note=str(note)[:255])


# ================================================================ uploads and moves
def _initials(name):
    words = [w for w in "".join(c if c.isalnum() else " " for c in name).split() if w]
    if not words:
        return "DOC"
    if len(words) == 1:
        return words[0][:3].upper()
    return "".join(w[0] for w in words[:3]).upper()


def make_reference(folder, when=None):
    """An automatic file reference: the initials of the top folder, the year and a number,
    e.g. HR/2026/0012 for the twelfth file of 2026 under Human resources."""
    top = (folder.ancestors() or [folder])[0]
    prefix = f"{_initials(top.name)}/{(when or timezone.localdate()):%Y}/"
    taken = set(Document.objects.filter(reference__startswith=prefix).values_list("reference", flat=True))
    n = len(taken) + 1
    while f"{prefix}{n:04d}" in taken:
        n += 1
    return f"{prefix}{n:04d}"


def upload(doc, user, folder):
    """Anyone uploads into any folder; the file is then open to them and to whoever has access."""
    doc.folder, doc.uploaded_by, doc.department_id = folder, user, user.department_id
    if not doc.reference:
        doc.reference = make_reference(folder)
    doc.save()
    log(doc, user, DocumentEvent.Action.UPLOADED, folder.path_label)
    return doc


def can_move(user, doc):
    return can_manage(user)


def move(doc, user, folder):
    if not can_move(user, doc):
        raise NotAllowed(gettext("You are not allowed to move files."))
    previous = doc.folder
    if previous.pk == folder.pk:
        return doc
    doc.folder = folder
    doc.save(update_fields=["folder", "updated_at"])
    log(doc, user, DocumentEvent.Action.MOVED,
        gettext("From {0} to {1}").format(previous.path_label, folder.path_label))
    if doc.uploaded_by_id and doc.uploaded_by_id != user.pk:
        notify([doc.uploaded_by], f"{user.full_name} moved your file “{doc.title}” to {folder.path_label}.",
               doc.get_absolute_url(), user, icon="folder", tone="blue")
    return doc


def can_delete(user, doc):
    return can_manage(user) or (doc.uploaded_by_id == user.pk and not doc.is_receipt)


def delete(doc, user):
    if not can_delete(user, doc):
        raise NotAllowed(gettext("You cannot delete this file."))
    folder = doc.folder
    doc.file.delete(save=False)
    doc.delete()
    return folder


def can_edit_folder(user, folder):
    return can_manage(user)


def can_delete_folder(user, folder):
    return can_manage(user)


def receipts_folder():
    """Where payment receipts are filed; made with the first receipt."""
    folder = Folder.objects.filter(for_receipts=True).order_by("pk").first()
    if folder is None:
        folder = Folder.objects.create(name="Payment receipts", for_receipts=True, color="green",
                                       description="Receipts of paid payment requests, filed automatically")
    return folder


@transaction.atomic
def receive_receipt(payment, step, user):
    """A receipt uploaded for a paid payment request is kept in the payment receipts folder.
    The file is copied, so the request and the folder each keep one."""
    from .models import Category

    folder = receipts_folder()
    original = os.path.basename(step.attachment.name)
    ext = os.path.splitext(original)[1].lower()
    with step.attachment.open("rb") as handle:
        data = handle.read()
    payee = payment.pay_account_name or payment.payee
    lines = [f"Receipt of payment request {payment.number} “{payment.title}”: {payment.currency} "
             f"{payment.amount:,.0f} paid on {payment.paid_on:%d %b %Y}"
             f"{' to ' + payee if payee else ''} ({payment.get_payment_method_display()}).",
             f"Uploaded by {user.full_name}."]
    if step.note:
        lines.append(step.note)
    doc = Document(
        payment_request=payment, title=f"Receipt · {payment.number} · {payment.title}"[:200],
        category=Category.FINANCE, description="\n\n".join(lines),
        confidentiality=Confidentiality.CONFIDENTIAL if ext in (".pdf", ".png", ".jpg", ".jpeg")
        else Confidentiality.GENERAL,
        original_name=original[:200], size=len(data), department=payment.requested_by.department,
        uploaded_by=user, folder=folder, reference=make_reference(folder))
    doc.file.save(original, ContentFile(data), save=False)
    doc.save()
    log(doc, user, DocumentEvent.Action.RECEIVED, f"Receipt of {payment.number}")
    return doc


# ================================================================ access requests
def _name(target):
    return target.title if isinstance(target, Document) else target.name


def _wants_text(value):
    return {"open": gettext("open"), "download": gettext("download"), "both": gettext("open and download")}[value]


def pending_request(user, doc):
    return AccessRequest.objects.filter(requester=user, status=AStatus.PENDING, document=doc).first()


def request_access(doc, user, wants, reason):
    """Ask for one file. Whole folders are only ever shared by an approver."""
    if not isinstance(doc, Document):
        raise NotAllowed(gettext("Access is requested for a single file, not for a whole folder."))
    if not missing_access(user, doc):
        raise NotAllowed(gettext("You already have this access."))
    if pending_request(user, doc):
        raise NotAllowed(gettext("You already asked for access to this; wait for the answer."))
    reason = (reason or "").strip()
    if not reason:
        raise NotAllowed(gettext("Say why you need it."))
    if wants not in Want.values:
        raise NotAllowed(gettext("Choose what you need."))
    ar = AccessRequest.objects.create(document=doc, requester=user, wants=wants, reason=reason)
    notify(approvers().exclude(pk=user.pk),
           f"{user.full_name} asks to {_wants_text(wants)} “{doc.title}”.",
           ar.get_absolute_url(), user, icon="key", tone="amber")
    return ar


def _one_line(text):
    return " ".join(str(text).split())


def email_approvers(ar, url):
    """Email everyone who can decide this request, each in their own language, with a link to it
    (`url`, absolute). A mail problem is logged and never stops the request: the approvers also
    get a notification in the app. Returns how many emails were sent."""
    people = [p for p in approvers().exclude(pk=ar.requester_id) if p.email]
    if not people:
        return 0
    connection = get_connection()
    try:
        connection.open()
    except Exception:
        log_errors.exception("Could not connect to the mail server for access request %s", ar.pk)
        return 0
    company, who, sent = CompanySettings.load().name, ar.requester, 0
    try:
        for person in people:
            with translation.override(person.language or settings.LANGUAGE_CODE):
                name = f"{who.full_name} ({who.department.name})" if who.department_id else who.full_name
                subject = gettext("{0}: {1} asks for access to “{2}”").format(company, who.full_name, ar.target_name)
                body = "\n".join([
                    gettext("Hello {0},").format(person.first_name), "",
                    gettext("{0} asks for access to a file and is waiting for your decision.").format(name), "",
                    f"{gettext('File')}: {ar.target_name}",
                    gettext("Access needed: {0}").format(ar.get_wants_display()),
                    gettext("Reason: {0}").format(ar.reason),
                    gettext("Request number: {0}").format(ar.number), "",
                    gettext("Approve or decline it here (you may need to sign in):"), url, "",
                    company])
            try:
                sent += connection.send_messages([EmailMessage(
                    _one_line(subject), body, settings.DEFAULT_FROM_EMAIL, [person.email])]) or 0
            except Exception:  # one bad address must not keep the others from hearing
                log_errors.exception("Could not email access request %s to user %s", ar.pk, person.pk)
    finally:
        try:
            connection.close()
        except Exception:
            log_errors.exception("Could not close the mail connection")
    return sent


def access_inbox(user):
    """Requests waiting for a decision, for those who decide them."""
    if not can_approve(user):
        return AccessRequest.objects.none()
    return AccessRequest.objects.filter(status=AStatus.PENDING).exclude(requester=user)


def can_see_access(user, ar):
    return can_approve(user) or ar.requester_id == user.pk


def can_decide(user, ar):
    return ar.is_pending and can_approve(user) and ar.requester_id != user.pk


def can_cancel_access(user, ar):
    return ar.is_pending and ar.requester_id == user.pk


def approve_access(ar, user, grant, expires_on=None, note=""):
    if not can_decide(user, ar):
        raise NotAllowed(gettext("You cannot decide this request."))
    if grant not in Want.values:
        raise NotAllowed(gettext("Choose what to allow."))
    with transaction.atomic():
        ar = AccessRequest.objects.select_for_update().get(pk=ar.pk)
        if not ar.is_pending:
            raise NotAllowed(gettext("This request has already been answered."))
        if ar.document_id:
            g, _ = DocumentGrant.objects.get_or_create(document=ar.document, user=ar.requester,
                                                       defaults={"granted_by": user, "request": ar})
        else:
            g, _ = DocumentGrant.objects.get_or_create(folder=ar.folder, document=None, user=ar.requester,
                                                       defaults={"granted_by": user, "request": ar})
        if not g.is_active:  # an expired grant starts again
            g.can_open = g.can_download = False
        g.can_open = g.can_open or grant in (Want.OPEN, Want.BOTH)
        g.can_download = g.can_download or grant in (Want.DOWNLOAD, Want.BOTH)
        g.expires_on, g.granted_by, g.request = expires_on, user, ar
        g.save()
        ar.status, ar.granted, ar.expires_on = AStatus.APPROVED, grant, expires_on
        ar.decided_by, ar.decided_at, ar.decision_note = user, timezone.now(), (note or "").strip()
        ar.save()
        until = gettext(" until {0}").format(format(local_date(expires_on), "%d %b %Y")) if expires_on else ""
        if ar.document_id:
            log(ar.document, user, DocumentEvent.Action.GRANTED,
                f"{ar.requester.full_name}: {Want(grant).label}{until} ({ar.number})")
    notify([ar.requester], f"Access granted: you can now {_wants_text(grant)} “{ar.target_name}”"
                           f"{' until ' + format(expires_on, '%d %b %Y') if expires_on else ''}.",
           ar.target_url, user, icon="check", tone="green")
    return ar


def decline_access(ar, user, reason):
    if not can_decide(user, ar):
        raise NotAllowed(gettext("You cannot decide this request."))
    reason = (reason or "").strip()
    if not reason:
        raise NotAllowed(gettext("Give a reason."))
    ar.status, ar.decided_by, ar.decided_at, ar.decision_note = AStatus.DECLINED, user, timezone.now(), reason
    ar.save()
    notify([ar.requester], f"Your request to {_wants_text(ar.wants)} “{ar.target_name}” was declined: {reason}",
           ar.get_absolute_url(), user, icon="x", tone="rose")
    return ar


def cancel_access(ar, user):
    if not can_cancel_access(user, ar):
        raise NotAllowed(gettext("Only the person who asked can cancel it."))
    ar.status = AStatus.CANCELLED
    ar.save(update_fields=["status", "updated_at"])
    return ar


# ================================================================ sharing directly
def can_share(user):
    return can_approve(user)


def department_members(department):
    return Employee.objects.filter(Q(department=department) | Q(departments_led=department), is_active=True).distinct()


def share(target, user, people=(), departments=(), grant=Want.OPEN, expires_on=None):
    """Give people and/or whole departments access to a file or a folder without a request.
    It replaces access they were given on this same file or folder before."""
    if not can_share(user):
        raise NotAllowed(gettext("You are not allowed to share files."))
    people, departments = list(people), list(departments)
    if not people and not departments:
        raise NotAllowed(gettext("Choose at least one person or department."))
    if grant not in Want.values:
        raise NotAllowed(gettext("Choose what to allow."))
    is_folder = isinstance(target, Folder)
    if not is_folder and target.is_confidential and grant != Want.OPEN:
        raise NotAllowed(gettext("A confidential file can only be opened, never downloaded."))
    if any(p.pk == user.pk for p in people):
        raise NotAllowed(gettext("You cannot give access to yourself. Send a request; another approver decides."))
    opens, downloads = grant in (Want.OPEN, Want.BOTH), grant in (Want.DOWNLOAD, Want.BOTH)
    mine = department_ids(user)
    if any(d.pk in mine for d in departments):
        missing = missing_access(user, target)
        if (opens and missing in ("open", "both")) or (downloads and missing in ("download", "both")):
            raise NotAllowed(gettext("This is your own department, so you would be giving yourself access you do "
                                     "not have. Share with your colleagues by name, or ask another approver."))
    where = {"folder": target, "document": None} if is_folder else {"document": target}
    values = {"can_open": opens, "can_download": downloads, "expires_on": expires_on, "granted_by": user,
              "request": None}
    until = gettext(" until {0}").format(format(local_date(expires_on), "%d %b %Y")) if expires_on else ""
    with transaction.atomic():
        for key, receivers in (("user", people), ("department", departments)):
            for receiver in receivers:
                g, _ = DocumentGrant.objects.update_or_create(**where, **{key: receiver}, defaults=values)
                if not is_folder:
                    log(target, user, DocumentEvent.Action.GRANTED, f"{g.who}: {Want(grant).label}{until}")
    told = list(people)
    for department in departments:
        told += department_members(department)
    notify(told, f"{user.full_name} shared “{_name(target)}” with you: you can now {_wants_text(grant)} it{until}.",
           target.get_absolute_url(), user, icon="user-plus", tone="green")
    return len(people) + len(departments)


def can_revoke(user, grant):
    return can_approve(user)


def revoke_grant(grant, user):
    if not can_revoke(user, grant):
        raise NotAllowed(gettext("You cannot withdraw access."))
    name, url = grant.target_name, grant.target_url
    told = list(department_members(grant.department)) if grant.department_id else [grant.user]
    if grant.document_id:
        log(grant.document, user, DocumentEvent.Action.REVOKED, f"{grant.who}: {grant.label}")
    grant.delete()
    notify(told, f"Your access to “{name}” was withdrawn.", url, user, icon="lock", tone="rose")
