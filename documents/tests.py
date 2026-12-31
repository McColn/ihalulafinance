import os
import shutil
import tempfile
from datetime import timedelta

from django.conf import settings
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.models import Notification
from employees.models import Department, Employee

from . import services as flow
from .defaults import seed_folders
from .models import AccessRequest, Document, DocumentEvent, DocumentGrant, Folder

PRIVATE = tempfile.mkdtemp(prefix="cms-test-private-")


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


def pdf_bytes(pages=2):
    import pymupdf
    pdf = pymupdf.open()
    for i in range(pages):
        page = pdf.new_page()
        page.insert_text((72, 72), f"Board minutes page {i + 1}")
    data = pdf.tobytes()
    pdf.close()
    return data


def pdf_upload(name="minutes.pdf", pages=2):
    return SimpleUploadedFile(name, pdf_bytes(pages), content_type="application/pdf")


@override_settings(PRIVATE_MEDIA_ROOT=PRIVATE)
class DocBase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(PRIVATE, ignore_errors=True)

    def setUp(self):
        mk = lambda email, first, **kw: Employee.objects.create_user(email, "x", first_name=first, last_name="T", **kw)
        self.ops = Department.objects.create(name="Operations")
        self.staff = mk("s@corp.test", "Sara", department=self.ops)
        self.colleague = mk("c@corp.test", "Carl", department=self.ops)
        self.librarian = mk("l@corp.test", "Lulu")
        self.librarian.groups.add(make_role("Librarian", "documents.manage_library"))
        self.approver = mk("a@corp.test", "Abel")
        self.approver.groups.add(make_role("Access approver", "documents.approve_access"))
        self.auditor = mk("au@corp.test", "Aisha")
        self.auditor.groups.add(make_role("Auditor", "documents.open_all_documents"))
        self.shared = Folder.objects.create(name="Minutes")
        self.records = Folder.objects.create(name="Staff records")

    def as_(self, user):
        self.client.force_login(user)

    def upload(self, user=None, level="general", file=None, folder=None, **extra):
        user = user or self.staff
        folder = folder or self.records
        self.as_(user)
        data = {"title": "Board minutes", "category": "minutes",
                "description": "Signed minutes", "folder": folder.pk, "upload": file or pdf_upload()}
        data.update(extra)
        before = Document.objects.order_by("-pk").first()
        r = self.client.post(reverse("doc_upload"), data)
        doc = Document.objects.order_by("-pk").first()
        if doc == before:
            return r, None
        if level != "general":  # uploads are non-confidential; receipts and the admin set this
            Document.objects.filter(pk=doc.pk).update(confidentiality=level)
            doc.refresh_from_db()
        return r, doc

    def ask(self, user, target, wants="open", reason="Preparing the audit"):
        self.as_(user)
        self.client.post(reverse("access_new", args=[target.pk]), {"wants": wants, "reason": reason})
        return AccessRequest.objects.filter(requester=user).order_by("-pk").first()

    def decide(self, user, ar, action, **data):
        self.as_(user)
        return self.client.post(reverse("access_act", args=[ar.pk, action]), data)


class UploadTests(DocBase):
    def test_nobody_gets_a_folder_automatically(self):
        for user in (self.staff, self.librarian):
            self.as_(user)
            for name in ("home", "library", "my_files"):
                self.client.get(reverse(name))
        self.assertEqual(set(Folder.objects.values_list("name", flat=True)), {"Minutes", "Staff records"})

    def test_anyone_uploads_into_any_folder_without_approval(self):
        r, doc = self.upload()
        folder = self.records
        self.assertRedirects(r, folder.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual((doc.folder, doc.uploaded_by, doc.department), (folder, self.staff, self.ops))
        self.assertTrue(doc.number.startswith("DOC-"))
        self.assertTrue(os.path.exists(os.path.join(PRIVATE, doc.file.name)))
        self.assertFalse(os.path.exists(os.path.join(str(settings.MEDIA_ROOT), doc.file.name)))
        self.assertTrue(doc.events.filter(action=DocumentEvent.Action.UPLOADED).exists())
        self.assertTrue(flow.can_open(self.staff, doc) and flow.can_download(self.staff, doc))

    def test_title_defaults_to_the_file_name(self):
        _, doc = self.upload(title="", file=pdf_upload("Q1 report.pdf"))
        self.assertEqual(doc.title, "Q1 report")

    def test_a_folder_must_be_chosen(self):
        self.as_(self.staff)
        r = self.client.post(reverse("doc_upload"), {"upload": pdf_upload()})
        self.assertFalse(Document.objects.exists())
        self.assertContains(self.client.get(r.url), "Choose the folder to upload to.")

    def test_uploading_does_not_open_other_peoples_files(self):
        _, theirs = self.upload(folder=self.shared)
        _, mine = self.upload(user=self.colleague, folder=self.shared, title="Mine")
        self.assertTrue(flow.can_open(self.colleague, mine))
        self.assertFalse(flow.can_open(self.colleague, theirs))
        self.assertFalse(flow.can_open(self.staff, mine))

    def test_my_files_lists_uploads_from_every_folder(self):
        self.upload(folder=self.shared, title="First of mine")
        self.upload(title="Second of mine")
        self.upload(user=self.colleague, title="Not mine")
        self.as_(self.staff)
        r = self.client.get(reverse("my_files"))
        self.assertContains(r, "First of mine")
        self.assertContains(r, "Second of mine")
        self.assertEqual([d.title for d in r.context["rows"]], ["Second of mine", "First of mine"])
        r = self.client.get(reverse("my_files") + "?q=First")
        self.assertEqual([d.title for d in r.context["rows"]], ["First of mine"])

    def test_no_classification_or_reference_to_fill_in(self):
        _, doc = self.upload(confidentiality="confidential", reference="MINE/1")
        self.assertEqual(doc.confidentiality, "general")
        year = doc.created_at.year
        self.assertEqual(doc.reference, f"SR/{year}/0001")  # Staff records
        _, second = self.upload(title="Second")
        self.assertEqual(second.reference, f"SR/{year}/0002")
        sub = Folder.objects.create(name="2027", parent=Folder.objects.create(name="Human resources"))
        _, hr = self.upload(user=self.librarian, folder=sub, title="Policy")
        self.assertEqual(hr.reference, f"HR/{year}/0001")
        self.as_(self.staff)
        r = self.client.get(reverse("library"))
        self.assertContains(r, '<select name="folder"')  # from the library the folder is chosen
        self.assertNotContains(r, 'name="confidentiality"')
        self.assertNotContains(r, 'name="reference"')

    def test_upload_goes_to_the_folder_you_are_in(self):
        for user in (self.librarian, self.staff):
            self.as_(user)
            r = self.client.get(self.shared.get_absolute_url())
            self.assertContains(r, "Uploading to")
            self.assertContains(r, f'<input type="hidden" name="folder" value="{self.shared.pk}"')

    def test_bad_files_are_refused(self):
        r, doc = self.upload(file=SimpleUploadedFile("x.exe", b"MZ"))
        self.assertIsNone(doc)
        self.assertContains(self.client.get(r.url), "Upload a PDF")
        r, doc = self.upload(file=SimpleUploadedFile("x.pdf", b"not a pdf"))
        self.assertIsNone(doc)
        self.assertContains(self.client.get(r.url), "could not be read")

    def test_a_missing_pdf_library_is_not_blamed_on_the_file(self):
        from unittest import mock
        upload = pdf_upload()
        with mock.patch.dict("sys.modules", {"pymupdf": None}), self.assertLogs("documents.forms", "ERROR"):
            r, doc = self.upload(file=upload)
        self.assertIsNone(doc)
        self.assertContains(self.client.get(r.url), "not set up on the server")

    def test_delete_own_file(self):
        _, doc = self.upload()
        self.as_(self.colleague)
        self.client.post(reverse("document_delete", args=[doc.pk]))
        self.assertTrue(Document.objects.filter(pk=doc.pk).exists())
        self.as_(self.staff)
        self.client.post(reverse("document_delete", args=[doc.pk]))
        self.assertFalse(Document.objects.filter(pk=doc.pk).exists())


class SeeingTests(DocBase):
    def test_others_see_the_file_but_cannot_open_or_download_it(self):
        _, doc = self.upload()
        self.as_(self.colleague)
        r = self.client.get(self.records.get_absolute_url())
        self.assertContains(r, "Board minutes")
        self.assertContains(r, "No access")
        r = self.client.get(doc.get_absolute_url())
        self.assertContains(r, "Request access")
        self.assertNotContains(r, "Signed minutes")  # the summary stays hidden
        self.assertEqual(self.client.get(reverse("document_view", args=[doc.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("document_file", args=[doc.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("document_page", args=[doc.pk, 1])).status_code, 404)

    def test_see_all_permission_opens_and_downloads_everything(self):
        _, doc = self.upload()
        self.as_(self.auditor)
        self.assertEqual(self.client.get(reverse("document_view", args=[doc.pk])).status_code, 200)
        r = self.client.get(reverse("document_file", args=[doc.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(doc.events.filter(action="downloaded", user=self.auditor).exists())
        self.assertEqual(flow.missing_access(self.auditor, doc.folder), "")

    def test_confidential_files_never_download(self):
        _, doc = self.upload(level="confidential")
        self.as_(self.auditor)
        r = self.client.get(reverse("document_view", args=[doc.pk]))
        self.assertContains(r, "viewer-page")
        self.assertEqual(self.client.get(reverse("document_file", args=[doc.pk])).status_code, 404)
        page = self.client.get(reverse("document_page", args=[doc.pk, 1]))
        self.assertEqual(page["Content-Type"], "image/jpeg")
        self.assertEqual(self.client.get(reverse("document_file", args=[doc.pk]) + "?inline=1").status_code, 404)

    def test_library_tabs_split_folders_by_access(self):
        self.upload()
        self.upload(user=self.colleague, folder=self.shared)
        access = self.client.get(reverse("library_access"))
        locked = self.client.get(reverse("library_locked"))
        self.assertEqual([c["folder"] for c in access.context["cards"]], [self.shared])
        self.assertEqual([c["folder"] for c in locked.context["cards"]], [self.records])
        for name in ("library", "my_files", "library_access", "library_locked", "access_list", "granted_list"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_search_marks_locked_files(self):
        _, doc = self.upload()
        self.as_(self.colleague)
        r = self.client.get(reverse("library") + "?q=Board")
        self.assertContains(r, doc.number)
        self.assertContains(r, "No access")

    def test_watermark_changes_the_page(self):
        from . import watermark
        _, doc = self.upload(level="confidential")
        plain = watermark.render_pdf_page(doc.file.path, 0, "Carl T · now", confidential=False)
        marked = watermark.render_pdf_page(doc.file.path, 0, "Carl T · now", confidential=True)
        self.assertNotEqual(plain, marked)
        self.assertEqual(marked[:2], b"\xff\xd8")  # a JPEG


class AccessRequestTests(DocBase):
    def test_file_request_approved_open_only(self):
        _, doc = self.upload()
        ar = self.ask(self.colleague, doc, wants="both")
        self.assertTrue(ar.is_pending)
        self.assertTrue(Notification.objects.filter(recipient=self.approver, url=ar.get_absolute_url()).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.staff, url=ar.get_absolute_url()).exists())
        # Asking twice is refused.
        self.ask(self.colleague, doc)
        self.assertEqual(AccessRequest.objects.filter(requester=self.colleague).count(), 1)
        # Only approvers decide; the owner of the file does not.
        self.decide(self.staff, ar, "approve", grant="both")
        ar.refresh_from_db()
        self.assertTrue(ar.is_pending)

        self.as_(self.approver)
        self.assertContains(self.client.get(reverse("access_list")), ar.number)
        self.decide(self.approver, ar, "approve", grant="open", note="For the audit")
        ar.refresh_from_db()
        self.assertEqual((ar.status, ar.granted, ar.decided_by), ("approved", "open", self.approver))
        self.assertTrue(flow.can_open(self.colleague, doc))
        self.assertFalse(flow.can_download(self.colleague, doc))
        self.assertTrue(doc.events.filter(action="granted").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.colleague, text__startswith="Access granted").exists())

        # Open only: shown as page images, the raw file stays out of reach.
        self.as_(self.colleague)
        r = self.client.get(reverse("document_view", args=[doc.pk]))
        self.assertContains(r, "viewer-page")
        self.assertNotContains(r, "?inline=1")
        self.assertEqual(self.client.get(reverse("document_file", args=[doc.pk]) + "?inline=1").status_code, 404)
        self.assertContains(self.client.get(reverse("granted_list")), doc.title)
        # A second request asks only for what is missing.
        ar2 = self.ask(self.colleague, doc, wants="download")
        self.decide(self.approver, ar2, "approve", grant="download")
        self.assertTrue(flow.can_download(self.colleague, doc))

    def test_a_whole_folder_cannot_be_requested(self):
        _, doc = self.upload()
        self.as_(self.colleague)
        page = self.client.get(doc.folder.get_absolute_url() + "?request=1")
        self.assertNotContains(page, "access-dialog")
        self.assertContains(page, doc.get_absolute_url() + "?request=1")  # each file still can be
        r = self.client.post(f"/documents/folders/{doc.folder_id}/request/", {"wants": "open", "reason": "All of it"})
        self.assertEqual(r.status_code, 404)
        with self.assertRaises(flow.NotAllowed):
            flow.request_access(doc.folder, self.colleague, "open", "All of it")
        self.assertFalse(AccessRequest.objects.exists())

    def test_older_folder_requests_still_work(self):
        _, doc = self.upload()
        ar = AccessRequest.objects.create(folder=doc.folder, requester=self.colleague, wants="both", reason="Audit")
        self.as_(self.approver)
        self.assertContains(self.client.get(ar.get_absolute_url()), doc.folder.name)
        self.decide(self.approver, ar, "approve", grant="both")
        _, later = self.upload(title="Later file")
        self.assertTrue(flow.can_open(self.colleague, doc) and flow.can_download(self.colleague, later))
        self.assertEqual(flow.folder_access(self.colleague)[doc.folder_id], "full")

    def test_decline_needs_a_reason_and_cancel(self):
        _, doc = self.upload()
        ar = self.ask(self.colleague, doc)
        self.decide(self.approver, ar, "decline", reason="")
        ar.refresh_from_db()
        self.assertTrue(ar.is_pending)
        self.decide(self.approver, ar, "decline", reason="Not your department")
        ar.refresh_from_db()
        self.assertEqual(ar.status, "declined")
        self.assertFalse(flow.can_open(self.colleague, doc))
        self.assertTrue(Notification.objects.filter(recipient=self.colleague, text__contains="declined").exists())

        ar = self.ask(self.colleague, doc)
        self.as_(self.staff)
        self.assertEqual(self.client.get(ar.get_absolute_url()).status_code, 404)  # not theirs to see
        self.decide(self.colleague, ar, "cancel")
        ar.refresh_from_db()
        self.assertEqual(ar.status, "cancelled")

    def test_expiry_and_withdrawal(self):
        _, doc = self.upload()
        ar = self.ask(self.colleague, doc, wants="both")
        yesterday = timezone.localdate() - timedelta(days=1)
        r = self.decide(self.approver, ar, "approve", grant="both", expires_on=yesterday.isoformat())
        self.assertContains(r, "today or a later date")
        self.decide(self.approver, ar, "approve", grant="both", expires_on=timezone.localdate().isoformat())
        self.assertTrue(flow.can_open(self.colleague, doc))
        grant = DocumentGrant.objects.get(user=self.colleague)
        DocumentGrant.objects.filter(pk=grant.pk).update(expires_on=yesterday)
        self.assertFalse(flow.can_open(self.colleague, doc))

        DocumentGrant.objects.filter(pk=grant.pk).update(expires_on=None)
        self.as_(self.colleague)
        self.client.post(reverse("grant_revoke", args=[grant.pk]))
        self.assertTrue(DocumentGrant.objects.filter(pk=grant.pk).exists())  # only approvers withdraw
        self.as_(self.approver)
        self.assertContains(self.client.get(reverse("granted_list") + "?show=all"), self.colleague.full_name)
        self.client.post(reverse("grant_revoke", args=[grant.pk]))
        self.assertFalse(DocumentGrant.objects.filter(pk=grant.pk).exists())
        self.assertFalse(flow.can_open(self.colleague, doc))
        self.assertTrue(Notification.objects.filter(recipient=self.colleague, text__contains="withdrawn").exists())

    def test_confidential_requests_offer_opening_only(self):
        _, doc = self.upload(level="confidential")
        ar = self.ask(self.colleague, doc, wants="both")
        self.assertIsNone(ar)
        ar = self.ask(self.colleague, doc, wants="open")
        self.decide(self.approver, ar, "approve", grant="both")
        ar.refresh_from_db()
        self.assertTrue(ar.is_pending)  # "both" is not offered for a confidential file
        self.decide(self.approver, ar, "approve", grant="open")
        self.assertTrue(flow.can_open(self.colleague, doc))
        self.assertFalse(flow.can_download(self.colleague, doc))

    def test_no_request_when_you_already_have_access(self):
        _, doc = self.upload()
        self.assertIsNone(self.ask(self.staff, doc))
        self.assertIsNone(self.ask(self.auditor, doc))

    def test_pages_render(self):
        _, doc = self.upload()
        ar = self.ask(self.colleague, doc)
        for user in (self.staff, self.colleague, self.approver, self.librarian, self.auditor):
            self.as_(user)
            for url in (reverse("library"), reverse("library_access"), reverse("library_locked"),
                        doc.folder.get_absolute_url(), self.shared.get_absolute_url(), doc.get_absolute_url(),
                        reverse("access_list"), reverse("access_list") + "?show=all", reverse("granted_list"),
                        reverse("granted_list") + "?show=all"):
                self.assertEqual(self.client.get(url).status_code, 200, (user, url))
            expected = 200 if user in (self.colleague, self.approver) else 404
            self.assertEqual(self.client.get(ar.get_absolute_url()).status_code, expected, user)


class AccessEmailTests(DocBase):
    def test_everyone_who_decides_is_emailed(self):
        _, doc = self.upload()
        second = Employee.objects.create_user("a2@corp.test", "x", first_name="Asha", last_name="T", language="sw")
        second.groups.add(Role.objects.get(name="Access approver"))
        Employee.objects.create_user("gone@corp.test", "x", first_name="Gone", last_name="T",
                                     is_active=False).groups.add(Role.objects.get(name="Access approver"))
        ar = self.ask(self.colleague, doc, reason="Preparing the audit")
        by_address = {m.to[0]: m for m in mail.outbox}
        self.assertEqual(set(by_address), {"a@corp.test", "a2@corp.test"})
        self.assertTrue(all(len(m.to) == 1 for m in mail.outbox))  # addresses are not shown to each other
        m = by_address["a@corp.test"]
        self.assertIn("Carl T asks for access to “Board minutes”", m.subject)
        for part in ("Carl T (Operations)", "Preparing the audit", ar.number,
                     f"http://testserver{ar.get_absolute_url()}"):
            self.assertIn(part, m.body)
        self.assertIn("Habari Asha", by_address["a2@corp.test"].body)

    def test_refused_requests_are_not_emailed(self):
        _, doc = self.upload()
        _, other = self.upload(title="Other")
        self.ask(self.colleague, doc)
        self.assertEqual(len(mail.outbox), 1)
        self.ask(self.colleague, doc)  # already waiting
        self.ask(self.colleague, other, reason="")
        self.assertEqual(len(mail.outbox), 1)

    def test_an_approver_who_asks_is_not_emailed(self):
        _, doc = self.upload()
        self.ask(self.approver, doc)
        self.assertEqual(mail.outbox, [])

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST="127.0.0.1", EMAIL_PORT=1)
    def test_a_mail_failure_does_not_lose_the_request(self):
        _, doc = self.upload()
        with self.assertLogs("documents.services", "ERROR"):
            ar = self.ask(self.colleague, doc)
        self.assertTrue(ar.is_pending)
        self.assertTrue(Notification.objects.filter(recipient=self.approver, url=ar.get_absolute_url()).exists())


class SharingTests(DocBase):
    def give(self, target, by=None, **data):
        self.as_(by or self.approver)
        name = "folder_share" if isinstance(target, Folder) else "document_share"
        return self.client.post(reverse(name, args=[target.pk]), {"grant": "open", **data})

    def test_share_a_file_with_one_person(self):
        _, doc = self.upload()
        r = self.give(doc, people=[self.colleague.pk])
        self.assertRedirects(r, doc.get_absolute_url())
        self.assertTrue(flow.can_open(self.colleague, doc))
        self.assertFalse(flow.can_download(self.colleague, doc))
        self.assertFalse(flow.can_open(self.librarian, doc))
        self.assertTrue(Notification.objects.filter(recipient=self.colleague, text__contains="shared").exists())
        self.assertTrue(doc.events.filter(action="granted", note__startswith="Carl T").exists())
        # Sharing again replaces what was given.
        self.give(doc, people=[self.colleague.pk], grant="both")
        self.assertTrue(flow.can_download(self.colleague, doc))
        self.give(doc, people=[self.colleague.pk], grant="open")
        self.assertFalse(flow.can_download(self.colleague, doc))
        self.assertEqual(DocumentGrant.objects.count(), 1)

    def test_department_access_follows_who_is_in_it(self):
        finance = Department.objects.create(name="Finance", head=self.librarian)
        sub = Folder.objects.create(name="2027", parent=self.shared)
        _, doc = self.upload(folder=sub)
        outsider = Employee.objects.create_user("o@corp.test", "x", first_name="Omar", last_name="T")
        self.give(self.shared, departments=[finance.pk], grant="both")
        self.assertTrue(flow.can_open(self.librarian, doc))  # heads the department
        self.assertFalse(flow.can_open(outsider, doc))
        self.assertFalse(flow.can_open(self.colleague, doc))
        outsider.department = finance
        outsider.save()
        self.assertTrue(flow.can_open(outsider, doc) and flow.can_download(outsider, doc))
        self.assertEqual(flow.folder_access(outsider)[self.shared.pk], "full")
        self.as_(outsider)
        self.assertContains(self.client.get(reverse("granted_list")), "through your department")
        outsider.department = self.ops
        outsider.save()
        self.assertFalse(flow.can_open(outsider, doc))

        grant = DocumentGrant.objects.get(department=finance)
        self.as_(self.approver)
        for url in (self.shared.get_absolute_url(), doc.get_absolute_url(), reverse("granted_list") + "?show=all"):
            self.assertContains(self.client.get(url), "whole department")
        self.client.post(reverse("grant_revoke", args=[grant.pk]))
        self.assertFalse(flow.can_open(self.librarian, doc))
        self.assertTrue(Notification.objects.filter(recipient=self.librarian, text__contains="withdrawn").exists())

    def test_department_access_can_end(self):
        _, doc = self.upload()
        self.colleague.department = Department.objects.create(name="Finance")
        self.colleague.save()
        self.give(doc, departments=[self.colleague.department_id], expires_on=timezone.localdate().isoformat())
        self.assertTrue(flow.can_open(self.colleague, doc))
        DocumentGrant.objects.update(expires_on=timezone.localdate() - timedelta(days=1))
        self.assertFalse(flow.can_open(self.colleague, doc))

    def test_only_those_who_give_access_share(self):
        _, doc = self.upload()
        for user in (self.staff, self.librarian, self.auditor):
            r = self.give(doc, by=user, people=[self.colleague.pk])
            self.assertEqual(r.status_code, 403)
            self.assertNotContains(self.client.get(doc.get_absolute_url()), "share-dialog")
            self.assertNotContains(self.client.get(doc.folder.get_absolute_url()), "share-dialog")
        self.assertFalse(DocumentGrant.objects.exists())

    def test_nobody_gives_access_to_themselves(self):
        _, doc = self.upload()
        self.assertEqual(self.give(doc, people=[self.approver.pk]).status_code, 200)  # not in the list
        with self.assertRaises(flow.NotAllowed):
            flow.share(doc, self.approver, people=[self.approver])
        self.approver.department = self.ops
        self.approver.save()
        self.assertContains(self.give(doc, departments=[self.ops.pk]), "your own department")
        self.assertFalse(DocumentGrant.objects.exists())
        # Their own file is fine: they can already open it.
        _, own = self.upload(user=self.approver, title="Own")
        self.give(own, departments=[self.ops.pk], grant="both")
        self.assertTrue(flow.can_open(self.colleague, own))

    def test_mistakes_are_shown_in_the_popup(self):
        _, doc = self.upload()
        r = self.give(doc)
        self.assertContains(r, "Choose at least one person or department.")
        self.assertContains(r, "data-open-on-load")
        yesterday = (timezone.localdate() - timedelta(days=1)).isoformat()
        self.assertContains(self.give(doc, people=[self.colleague.pk], expires_on=yesterday), "today or a later date")
        self.assertRedirects(self.client.get(reverse("document_share", args=[doc.pk])), doc.get_absolute_url() + "?share=1")
        _, secret = self.upload(level="confidential", title="Secret")
        self.give(secret, people=[self.colleague.pk], grant="both")
        self.assertFalse(DocumentGrant.objects.exists())
        self.give(secret, people=[self.colleague.pk], grant="open")
        self.assertTrue(flow.can_open(self.colleague, secret))
        self.assertFalse(flow.can_download(self.colleague, secret))


class RetirePersonalFoldersTests(TransactionTestCase):
    """Migration 0008 on data from before."""

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_empty_ones_go_and_files_are_kept(self):
        executor = MigrationExecutor(connection)
        executor.migrate([("documents", "0007_shared_access")])
        apps = executor.loader.project_state([("documents", "0007_shared_access")]).apps
        OldFolder, OldDocument = apps.get_model("documents", "Folder"), apps.get_model("documents", "Document")
        User = apps.get_model("employees", "Employee")
        sara, carl, twin = (User.objects.create(email=f"{n}@corp.test", first_name=n) for n in ("sara", "carl", "twin"))
        OldFolder.objects.create(name="Staff files")  # someone's own folder of that name stays apart
        full = OldFolder.objects.create(name="Sara T", owner=sara)
        same_name = OldFolder.objects.create(name="Sara T", owner=twin)
        OldFolder.objects.create(name="Carl T", owner=carl)
        added = OldDocument.objects.create(title="Added by a manager", folder=full, uploaded_by=carl)
        OldDocument.objects.create(title="Twin's", folder=same_name, uploaded_by=twin)

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        self.assertFalse(Folder.objects.filter(name="Carl T").exists())
        folder = Folder.objects.get(pk=full.pk)
        self.assertEqual(folder.path_label, "Staff files (2) / Sara T")
        self.assertEqual(Folder.objects.get(pk=same_name.pk).path_label, "Staff files (2) / Sara T (2)")
        doc = Document.objects.get(pk=added.pk)
        self.assertEqual(doc.folder, folder)
        self.assertTrue(flow.can_open(Employee.objects.get(pk=sara.pk), doc))
        self.assertFalse(flow.can_open(Employee.objects.get(pk=twin.pk), doc))


class ManagerTests(DocBase):
    def test_move_between_folders(self):
        _, doc = self.upload()
        self.as_(self.staff)
        self.client.post(reverse("document_move", args=[doc.pk]), {"folder": self.shared.pk})
        doc.refresh_from_db()
        self.assertNotEqual(doc.folder, self.shared)  # only managers move files
        self.as_(self.librarian)
        self.client.post(reverse("document_move", args=[doc.pk]), {"folder": self.shared.pk})
        doc.refresh_from_db()
        self.assertEqual(doc.folder, self.shared)
        self.assertTrue(doc.events.filter(action="moved").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.staff, text__contains="moved").exists())
        # The uploader keeps access to their file wherever it goes.
        self.assertTrue(flow.can_open(self.staff, doc))

    def test_folders_are_made_by_managers(self):
        self.as_(self.staff)
        self.assertEqual(self.client.get(reverse("folder_add")).status_code, 403)
        self.as_(self.librarian)
        r = self.client.post(reverse("folder_add"), {"name": "Contracts", "color": "violet"})
        folder = Folder.objects.get(name="Contracts")
        self.assertRedirects(r, folder.get_absolute_url(), fetch_redirect_response=False)
        self.client.post(reverse("folder_add"), {"name": "2027", "parent": folder.pk, "color": "blue"})
        sub = Folder.objects.get(name="2027")
        self.assertEqual(sub.parent, folder)
        # A folder with something in it cannot be deleted.
        self.client.post(reverse("folder_delete", args=[folder.pk]))
        self.assertTrue(Folder.objects.filter(pk=folder.pk).exists())
        self.client.post(reverse("folder_delete", args=[sub.pk]))
        self.client.post(reverse("folder_delete", args=[folder.pk]))
        self.assertFalse(Folder.objects.filter(name__in=["Contracts", "2027"]).exists())

    def test_standard_folders_are_added_once(self):
        added = seed_folders()
        self.assertGreater(added, 10)
        self.assertEqual(seed_folders(), 0)
        self.assertTrue(Folder.objects.filter(name="Policies", parent__name="Human resources").exists())

    def test_menu_and_permissions(self):
        perms = catalog_permissions()
        for key in ("documents.manage_library", "documents.open_all_documents", "documents.approve_access"):
            self.assertIn(key, perms)
        self.assertNotIn("documents.view_all_document_requests", perms)
        _, doc = self.upload()
        self.ask(self.colleague, doc)
        self.as_(self.approver)
        r = self.client.get(reverse("library"))
        self.assertContains(r, reverse("granted_list"))
        self.assertContains(r, reverse("access_list"))
