"""Signatures, company stamp, the one-page sick form and Excel/PDF downloads."""
import base64
import shutil
import tempfile
from datetime import date
from io import BytesIO

import pymupdf
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image, ImageDraw

from core.models import CompanySettings
from employees.models import Employee
from leaves.certificate import certificate_pdf
from leaves.models import LeaveRequest, LeaveStep, LeaveType

TEMP = tempfile.mkdtemp()


def picture(color=(10, 30, 120)):
    image = Image.new("RGB", (500, 200), "white")
    ImageDraw.Draw(image).line([(30, 150), (150, 40), (220, 160), (300, 60), (470, 110)], fill=color, width=8)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@override_settings(PRIVATE_MEDIA_ROOT=TEMP, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SignatureAndExportTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP, ignore_errors=True)

    def setUp(self):
        self.admin = Employee.objects.create_superuser(email="admin@corp.test", password="x", first_name="Ada",
                                                       last_name="Admin")
        self.staff = Employee.objects.create_user(email="staff@corp.test", password="x", first_name="Juma",
                                                  last_name="Ali")
        self.other = Employee.objects.create_user(email="other@corp.test", password="x", first_name="Neema",
                                                  last_name="John")

    def sign(self, user, **data):
        self.client.force_login(user)
        return self.client.post(reverse("my_signature"), data, follow=True)

    def test_draw_and_attach_and_privacy(self):
        data = "data:image/png;base64," + base64.b64encode(picture()).decode()
        self.sign(self.staff, signature_data=data)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.signature)
        url = reverse("signature_image", args=[self.staff.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.sign(self.other, signature_file=SimpleUploadedFile("s.png", picture(), "image/png"))
        self.other.refresh_from_db()
        self.assertTrue(self.other.signature)

    def test_blank_and_bad_pictures_are_refused(self):
        blank = BytesIO()
        Image.new("RGB", (300, 100), "white").save(blank, "PNG")
        for content in (blank.getvalue(), b"not a picture"):
            self.sign(self.staff, signature_file=SimpleUploadedFile("s.png", content, "image/png"))
            self.staff.refresh_from_db()
            self.assertFalse(self.staff.signature)

    def test_admin_sets_signature_when_adding_staff(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("employee_add")), "data-signature-pad")
        response = self.client.post(reverse("employee_add"), {
            "first_name": "New", "last_name": "Person", "email": "new@corp.test", "employment_type": "full_time",
            "date_joined": "2026-01-05", "is_active": "on",
            "deductions-TOTAL_FORMS": "0", "deductions-INITIAL_FORMS": "0",
            "signature_file": SimpleUploadedFile("s.png", picture(), "image/png")})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Employee.objects.get(email="new@corp.test").signature)
        self.assertContains(self.client.get(reverse("employee_edit", args=[self.admin.pk])), "data-signature-pad")

    def test_stamp_in_company_settings(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("company_settings")), "stamp_file")
        company = CompanySettings.load()
        company.stamp.save("s.png", ContentFile(picture()))
        self.assertEqual(self.client.get(reverse("company_stamp")).status_code, 200)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("company_stamp")).status_code, 403)

    def test_sick_form_is_one_page_with_signatures_and_stamp(self):
        kind = LeaveType.objects.filter(needs_certificate=True).first()
        company = CompanySettings.load()
        company.address = "Plot 123, A Very Long Road Name, Industrial Area, Dar es Salaam, Tanzania " * 2
        company.stamp.save("s.png", ContentFile(picture((150, 0, 0))), save=True)
        self.staff.signature.save("s.png", ContentFile(picture()), save=True)
        self.admin.signature.save("s.png", ContentFile(picture((0, 90, 0))), save=True)
        req = LeaveRequest.objects.create(
            employee=self.staff, leave_type=kind, requested_type=kind, start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 6), days=5, reason="Very long reason. " * 500, status="approved",
            decided_by=self.admin)
        LeaveStep.objects.create(request=req, action="submitted", author=self.staff)
        document = pymupdf.open(stream=certificate_pdf(req, company), filetype="pdf")
        self.assertEqual(document.page_count, 1)
        self.assertEqual(len(document[0].get_images()), 3)

    def test_every_report_downloads_as_excel_and_pdf(self):
        self.client.force_login(self.admin)
        names = ["trial_balance", "balance_sheet", "income_statement", "company_report", "journal_list",
                 "account_list", "leave_list", "leave_balances", "asset_list", "maintenance_list", "payroll_list",
                 "request_list", "payment_queue"]
        urls = [reverse(n) + "?export=xlsx" for n in names]
        urls += [reverse("maintenance_list") + f"?export=xlsx&tab={t}" for t in ("history", "cover")]
        urls += [reverse("payment_queue") + f"?export=xlsx&tab={t}" for t in ("paid", "payroll")]
        urls += [reverse("employee_export") + "?a=1", reverse("cash_flow_export") + "?a=1"]
        from accounting.models import Account
        urls.append(reverse("account_ledger", args=[Account.objects.first().pk]) + "?export=xlsx")
        for url in urls:
            with self.subTest(url=url):
                sheet = self.client.get(url)
                self.assertEqual(sheet.status_code, 200)
                self.assertIn("spreadsheetml", sheet["Content-Type"])
                pdf = self.client.get(url + "&pdf=1")
                self.assertEqual(pdf["Content-Type"], "application/pdf")
                self.assertTrue(pdf.content.startswith(b"%PDF"))
