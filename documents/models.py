"""
Documents: people allowed to manage folders create them; everyone uploads into any folder.

* Folder         – the directory tree.
* Document       – an uploaded file, always in a folder.
* AccessRequest  – someone asks to open and/or download a file (a folder only in older requests).
* DocumentGrant  – access to one file or one folder, for a person or a whole department:
                   from an approved request, or shared directly by an approver.
* DocumentEvent  – the audit trail: uploaded, moved, opened, downloaded, access granted.

Everyone sees every folder and file name. A file opens for whoever uploaded it, for
the people and departments given access, and for those allowed to see every file.
Confidential files open only inside the app, watermarked, and never download.
"""
import os
import uuid

from django.conf import settings
from django.db import models
from django.urls import reverse

from employees.models import TONES, Department

from .storage import private_storage
from django.utils.translation import gettext_lazy
from django.utils.translation import gettext


class Category(models.TextChoices):
    POLICY = "policy", gettext_lazy("Policy & procedure")
    CONTRACT = "contract", gettext_lazy("Contract & agreement")
    REPORT = "report", gettext_lazy("Report")
    MINUTES = "minutes", gettext_lazy("Minutes of meeting")
    LETTER = "letter", gettext_lazy("Letter & correspondence")
    FINANCE = "finance", gettext_lazy("Financial record")
    PERSONNEL = "personnel", gettext_lazy("Personnel record")
    CERTIFICATE = "certificate", gettext_lazy("Certificate & licence")
    OTHER = "other", gettext_lazy("Other")


CATEGORY_TONES = {"policy": "indigo", "contract": "violet", "report": "blue", "minutes": "teal",
                  "letter": "slate", "finance": "green", "personnel": "orange", "certificate": "amber",
                  "other": "slate"}


class Confidentiality(models.TextChoices):
    GENERAL = "general", gettext_lazy("Non-confidential")
    CONFIDENTIAL = "confidential", gettext_lazy("Confidential")


KINDS = {".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image", ".doc": "word", ".docx": "word",
         ".xls": "excel", ".xlsx": "excel", ".ppt": "slides", ".pptx": "slides"}
KIND_LABELS = {"pdf": gettext_lazy("PDF"), "image": gettext_lazy("Image"), "word": gettext_lazy("Word"), "excel": gettext_lazy("Excel"), "slides": gettext_lazy("PowerPoint"),
               "other": gettext_lazy("File")}
KIND_TONES = {"pdf": "rose", "image": "teal", "word": "blue", "excel": "green", "slides": "orange",
              "other": "slate"}


def upload_path(instance, filename):
    """documents/2026/12/<random>.pdf – the original name is kept on the record, not on disk."""
    from django.utils import timezone
    ext = os.path.splitext(filename)[1].lower()
    now = timezone.now()
    return f"documents/{now:%Y}/{now:%m}/{uuid.uuid4().hex}{ext}"


class FileInfo(models.Model):
    """What every document-like record carries: the file and how it is described."""
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER)
    description = models.TextField(gettext_lazy("Summary"), blank=True)
    confidentiality = models.CharField(max_length=12, choices=Confidentiality.choices,
                                       default=Confidentiality.GENERAL)
    file = models.FileField(upload_to=upload_path, storage=private_storage, max_length=255)
    original_name = models.CharField(max_length=200)
    size = models.PositiveIntegerField(default=0)

    class Meta:
        abstract = True

    @property
    def extension(self):
        return os.path.splitext(self.original_name)[1].lower()

    @property
    def kind(self):
        return KINDS.get(self.extension, "other")

    @property
    def kind_label(self):
        return KIND_LABELS[self.kind]

    @property
    def kind_tone(self):
        return KIND_TONES[self.kind]

    @property
    def previewable(self):
        """Can be opened inside the app (and so watermarked)."""
        return self.kind in ("pdf", "image")

    @property
    def is_confidential(self):
        return self.confidentiality == Confidentiality.CONFIDENTIAL

    @property
    def category_tone(self):
        return CATEGORY_TONES.get(self.category, "slate")


class Folder(models.Model):
    name = models.CharField(max_length=120)
    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="children",
                               verbose_name=gettext_lazy("Inside"))
    # The folder payment receipts are filed in (created with the first receipt; it may be renamed or moved).
    for_receipts = models.BooleanField(default=False, editable=False)
    description = models.CharField(max_length=255, blank=True)
    color = models.CharField(max_length=12, choices=TONES, default="indigo")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.path_label

    def get_absolute_url(self):
        return reverse("library_folder", args=[self.pk])

    def ancestors(self):
        """From the top folder down to this one's parent."""
        chain, node, seen = [], self.parent, set()
        while node is not None and node.pk not in seen:
            seen.add(node.pk)
            chain.append(node)
            node = node.parent
        return list(reversed(chain))

    @property
    def path_label(self):
        return " / ".join([f.name for f in self.ancestors()] + [self.name])


class Document(FileInfo):
    """An uploaded file, kept in a folder."""
    reference = models.CharField(gettext_lazy("File reference"), max_length=60, blank=True,
                                 help_text=gettext_lazy("Your registry number, e.g. HR/POL/2026/04."))
    # Set for a payment receipt: the people on that payment request may open it too.
    payment_request = models.ForeignKey("payments.PaymentRequest", on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name="documents")
    folder = models.ForeignKey(Folder, on_delete=models.PROTECT, related_name="documents")
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                   verbose_name=gettext_lazy("From department"))
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]
        permissions = [
            ("manage_library", "Create and manage folders, and move files between them"),
            ("open_all_documents", "See, open and download every file"),
            ("approve_access", "Decide access requests and share files and folders"),
        ]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("document_detail", args=[self.pk])

    @property
    def number(self):
        if self.payment_request_id and self.payment_request:
            return f"{self.payment_request.number}-RCT"
        return f"DOC-{self.created_at:%Y}-{self.pk:04d}" if self.pk and self.created_at else "DOC-new"

    @property
    def is_receipt(self):
        return self.payment_request_id is not None


class DocumentEvent(models.Model):
    """The audit trail of a file."""

    class Action(models.TextChoices):
        UPLOADED = "uploaded", gettext_lazy("Uploaded")
        RECEIVED = "received", gettext_lazy("Received")
        MOVED = "moved", gettext_lazy("Moved")
        UPDATED = "updated", gettext_lazy("Details changed")
        VIEWED = "viewed", gettext_lazy("Opened")
        DOWNLOADED = "downloaded", gettext_lazy("Downloaded")
        GRANTED = "granted", gettext_lazy("Access granted")
        REVOKED = "revoked", gettext_lazy("Access withdrawn")

    ICONS = {"uploaded": "upload", "received": "inbox", "moved": "folder-move", "updated": "edit", "viewed": "eye",
             "downloaded": "download", "granted": "user-plus", "revoked": "x"}
    TONES = {"uploaded": "indigo", "received": "indigo", "moved": "blue", "updated": "slate", "viewed": "teal",
             "downloaded": "amber", "granted": "green", "revoked": "rose"}

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="events")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    action = models.CharField(max_length=12, choices=Action.choices)
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    @property
    def icon(self):
        return self.ICONS.get(self.action, "file")

    @property
    def tone(self):
        return self.TONES.get(self.action, "slate")


class Want(models.TextChoices):
    OPEN = "open", gettext_lazy("Open in the app")
    DOWNLOAD = "download", gettext_lazy("Download")
    BOTH = "both", gettext_lazy("Open and download")


class Target(models.Model):
    """A file, or a whole folder (with its subfolders)."""
    document = models.ForeignKey(Document, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    folder = models.ForeignKey(Folder, on_delete=models.CASCADE, null=True, blank=True, related_name="+")

    class Meta:
        abstract = True

    @property
    def target(self):
        return self.document if self.document_id else self.folder

    @property
    def target_name(self):
        return self.document.title if self.document_id else self.folder.name

    @property
    def is_folder(self):
        return self.folder_id is not None and not self.document_id

    @property
    def target_url(self):
        return self.target.get_absolute_url()


class DocumentGrant(Target):
    """Access given to one person or one department on one file or one folder, through an
    approved request or shared directly. A department's access covers whoever is in it today."""
    document = models.ForeignKey(Document, on_delete=models.CASCADE, null=True, blank=True, related_name="grants")
    folder = models.ForeignKey(Folder, on_delete=models.CASCADE, null=True, blank=True, related_name="grants")
    # Exactly one of the two is set.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
                             related_name="document_grants")
    department = models.ForeignKey(Department, on_delete=models.CASCADE, null=True, blank=True,
                                   related_name="document_grants")
    can_open = models.BooleanField(default=False)
    can_download = models.BooleanField(default=False)
    expires_on = models.DateField(gettext_lazy("Access until"), null=True, blank=True)
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    request = models.ForeignKey("AccessRequest", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["document", "user"], condition=models.Q(document__isnull=False),
                                    name="one_file_grant_per_person"),
            models.UniqueConstraint(fields=["folder", "user"], condition=models.Q(document__isnull=True),
                                    name="one_folder_grant_per_person"),
            models.UniqueConstraint(fields=["document", "department"], condition=models.Q(document__isnull=False),
                                    name="one_file_grant_per_department"),
            models.UniqueConstraint(fields=["folder", "department"], condition=models.Q(document__isnull=True),
                                    name="one_folder_grant_per_department"),
        ]

    @property
    def who(self):
        """The name of the person or department."""
        return self.department.name if self.department_id else self.user.full_name

    @property
    def label(self):
        if self.can_open and self.can_download:
            return gettext("Open and download")
        return gettext("Open only") if self.can_open else gettext("Download only")

    @property
    def is_active(self):
        from django.utils import timezone
        return self.expires_on is None or self.expires_on >= timezone.localdate()


class AccessRequest(Target):
    """Someone asks to open and/or download a file they cannot (a folder only in older requests).

    Anyone allowed to decide access requests ("documents.approve_access") answers it."""

    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("Pending")
        APPROVED = "approved", gettext_lazy("Approved")
        DECLINED = "declined", gettext_lazy("Declined")
        CANCELLED = "cancelled", gettext_lazy("Cancelled")

    TONES = {"pending": "amber", "approved": "green", "declined": "rose", "cancelled": "slate"}

    document = models.ForeignKey(Document, on_delete=models.CASCADE, null=True, blank=True,
                                 related_name="access_requests")
    folder = models.ForeignKey(Folder, on_delete=models.CASCADE, null=True, blank=True,
                               related_name="access_requests")
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    wants = models.CharField(gettext_lazy("Access needed"), max_length=10, choices=Want.choices, default=Want.OPEN)
    reason = models.TextField(gettext_lazy("Why you need it"))
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    granted = models.CharField(max_length=10, choices=Want.choices, blank=True)
    expires_on = models.DateField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]

    def __str__(self):
        return f"{self.number} · {self.target_name}"

    def get_absolute_url(self):
        return reverse("access_detail", args=[self.pk])

    @property
    def number(self):
        return f"ACC-{self.created_at:%Y}-{self.pk:04d}" if self.pk and self.created_at else "ACC-new"

    @property
    def tone(self):
        return self.TONES[self.status]

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING
