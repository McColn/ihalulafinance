import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal as D
from io import BytesIO, StringIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.models import Notification
from core.navigation import BADGES
from employees.models import Department, Employee

from . import services as flow
from .models import LeaveFlowStep, LeaveRequest, LeaveStep, LeaveType, PublicHoliday

PRIVATE = tempfile.mkdtemp(prefix="cms-test-leaves-")
Status, Cert = LeaveRequest.Status, LeaveRequest.Certificate


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


def next_monday(weeks=2):
    today = timezone.localdate()
    return today + timedelta(days=(7 - today.weekday()) % 7 + 7 * weeks)


def pdf_file(name="cert.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.4\n%test\n", content_type="application/pdf")


@override_settings(PRIVATE_MEDIA_ROOT=PRIVATE)
class LeaveTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(PRIVATE, ignore_errors=True)

    def setUp(self):
        LeaveFlowStep.objects.all().delete()
        PublicHoliday.objects.all().delete()
        LeaveFlowStep.objects.create(order=1, kind="supervisor", label="Supervisor")
        LeaveFlowStep.objects.create(order=2, kind="head", label="Head of department")
        self.hr = Employee.objects.create_user("hr@corp.test", "x", first_name="Hana", last_name="HR")
        self.hr.groups.add(make_role("HR", "leaves.view_all_leaves", "leaves.manage_leaves",
                                     "leaves.manage_leave_settings", "employees.view_employee"))
        self.head = Employee.objects.create_user("head@corp.test", "x", first_name="Hamisi", last_name="Head")
        self.dept = Department.objects.create(name="Operations", head=self.head)
        self.boss = Employee.objects.create_user("boss@corp.test", "x", first_name="Bakari", last_name="Boss",
                                                 department=self.dept)
        self.sara = Employee.objects.create_user("s@corp.test", "x", first_name="Sara", last_name="Staff",
                                                 department=self.dept, manager=self.boss, gender="female")
        self.al = LeaveType.objects.get(code="AL")
        self.sl = LeaveType.objects.get(code="SL")
        self.ul = LeaveType.objects.get(code="UL")
        self.pl = LeaveType.objects.get(code="PL")

    def apply(self, t=None, start=None, days=5, user=None, **extra):
        user = user or self.sara
        self.client.force_login(user)
        start = start or next_monday()
        data = {"leave_type": (t or self.al).pk, "start": start, "end": start + timedelta(days=days - 1),
                "reason": "Rest", **extra}
        return self.client.post(reverse("leave_apply"), data)

    # ------------------------------------------------------------ counting
    def test_working_days_leave_out_weekends_and_holidays(self):
        cl = LeaveType.objects.get(code="CL")  # working days
        monday = next_monday()
        PublicHoliday.objects.create(date=monday + timedelta(days=2), name="Test day", every_year=False)
        self.assertEqual(flow.count_days(cl, monday, monday + timedelta(days=6)), 4)
        self.assertEqual(flow.count_days(self.al, monday, monday + timedelta(days=6)), 7)  # calendar days

    # ------------------------------------------------------------ the flow
    def test_apply_then_approve_along_the_flow(self):
        with self.captureOnCommitCallbacks(execute=True):
            r = self.apply(days=5)
        req = LeaveRequest.objects.get()
        self.assertRedirects(r, req.get_absolute_url())
        self.assertEqual(req.days, 5)
        self.assertEqual(req.step.kind, "supervisor")
        year = req.start_date.year
        self.assertEqual(flow.balance(self.sara, self.al, year)["pending"], 5)
        self.assertEqual(BADGES["leave_inbox"](self.boss), 1)
        self.assertTrue(Notification.objects.filter(recipient=self.boss).exists())

        self.client.force_login(self.boss)
        self.client.post(reverse("leave_act", args=[req.pk, "approve"]), {"leave_type": self.al.pk, "note": "ok"})
        req.refresh_from_db()
        self.assertEqual((req.status, req.step.kind), (Status.PENDING, "head"))
        self.assertEqual(BADGES["leave_inbox"](self.head), 1)

        self.client.force_login(self.head)
        self.client.post(reverse("leave_act", args=[req.pk, "approve"]), {"leave_type": self.al.pk})
        req.refresh_from_db()
        self.assertEqual(req.status, Status.APPROVED)
        b = flow.balance(self.sara, self.al, year)
        self.assertEqual((b["taken"], b["pending"]), (5, 0))
        self.assertEqual(b["available"], b["entitled"] - 5)
        self.assertEqual(list(req.steps.values_list("action", flat=True)), ["submitted", "forwarded", "approved"])

    def test_step_with_nobody_is_skipped(self):
        self.sara.manager = None
        self.sara.save()
        self.apply()
        self.assertEqual(LeaveRequest.objects.get().step.kind, "head")

    def test_no_flow_goes_to_hr(self):
        LeaveFlowStep.objects.all().delete()
        self.apply()
        req = LeaveRequest.objects.get()
        self.assertIsNone(req.step)
        self.assertTrue(flow.can_act(self.hr, req))
        flow.approve(req, self.hr)
        req.refresh_from_db()
        self.assertEqual(req.status, Status.APPROVED)

    def test_reject_and_cancel(self):
        self.apply()
        req = LeaveRequest.objects.get()
        self.client.force_login(self.boss)
        self.client.post(reverse("leave_act", args=[req.pk, "reject"]), {"reason": ""})
        req.refresh_from_db()
        self.assertEqual(req.status, Status.PENDING)  # a reason is required
        self.client.post(reverse("leave_act", args=[req.pk, "reject"]), {"reason": "Audit that week"})
        req.refresh_from_db()
        self.assertEqual(req.status, Status.REJECTED)

        self.apply(start=next_monday(4))
        other = LeaveRequest.objects.get(status=Status.PENDING)
        self.client.post(reverse("leave_act", args=[other.pk, "cancel"]), {"reason": ""})
        other.refresh_from_db()
        self.assertEqual(other.status, Status.CANCELLED)
        self.assertEqual(flow.balance(self.sara, self.al, other.start_date.year)["pending"], 0)

    # ------------------------------------------------------------ not enough days
    def test_shortage_must_be_counted_against_another_type(self):
        year = next_monday().year
        b = flow.balance(self.sara, self.al, year)
        flow.adjust(self.sara, self.al, year, -(b["entitled"] - 3), "Used in old system", self.hr)
        self.apply(days=5)  # only 3 left: allowed to apply, the approver decides
        req = LeaveRequest.objects.get()
        flow.approve(req, self.boss)
        req.refresh_from_db()
        with self.assertRaisesMessage(flow.NotAllowed, "Not enough annual leave"):
            flow.approve(req, self.head)
        self.client.force_login(self.head)
        r = self.client.get(req.get_absolute_url())
        self.assertContains(r, "short")
        self.client.post(reverse("leave_act", args=[req.pk, "approve"]), {"leave_type": self.ul.pk})
        req.refresh_from_db()
        self.assertEqual((req.status, req.leave_type, req.requested_type), (Status.APPROVED, self.ul, self.al))
        self.assertTrue(req.steps.filter(action=LeaveStep.Action.TYPE).exists())
        self.assertEqual(flow.balance(self.sara, self.al, year)["taken"], 0)

    # ------------------------------------------------------------ rules
    def test_rules_are_explained(self):
        r = self.apply(t=self.pl)  # paternity: men only, not offered to Sara
        self.assertEqual(r.status_code, 200)
        self.assertFalse(LeaveRequest.objects.exists())
        r = self.apply(start=timezone.localdate() - timedelta(days=3))
        self.assertContains(r, "cannot start in the past")
        r = self.apply(start=timezone.localdate() + timedelta(days=1))
        self.assertContains(r, "days before it starts")
        self.apply()
        r = self.apply(start=next_monday() + timedelta(days=2))
        self.assertContains(r, "overlap")
        self.assertEqual(LeaveRequest.objects.count(), 1)

    # ------------------------------------------------------------ sick leave certificate
    def test_sick_leave_certificate_round_trip(self):
        start = timezone.localdate() - timedelta(days=2)
        r = self.apply(t=self.sl, start=start, days=2)  # sick leave may be backdated
        req = LeaveRequest.objects.get()
        self.assertEqual(req.certificate_status, Cert.AWAITING)
        self.assertEqual(BADGES["certs_missing"](self.sara), 1)
        r = self.client.get(reverse("leave_form_pdf", args=[req.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))

        self.client.post(reverse("leave_act", args=[req.pk, "certificate"]), {"certificate": pdf_file()})
        req.refresh_from_db()
        self.assertEqual(req.certificate_status, Cert.UPLOADED)
        self.assertEqual(BADGES["certs_missing"](self.sara), 0)
        self.assertEqual(BADGES["certs_to_check"](self.hr), 1)

        self.client.force_login(self.boss)  # not HR: cannot verify, cannot open someone else's... unless involved
        self.client.post(reverse("leave_act", args=[req.pk, "check"]), {"verdict": "ok"})
        req.refresh_from_db()
        self.assertEqual(req.certificate_status, Cert.UPLOADED)

        self.client.force_login(self.hr)
        self.assertEqual(self.client.get(reverse("leave_certificates")).status_code, 200)
        self.client.post(reverse("leave_act", args=[req.pk, "check"]),
                         {"verdict": "no", "note": "No stamp", "next": reverse("leave_certificates")})
        req.refresh_from_db()
        self.assertEqual(req.certificate_status, Cert.REJECTED)
        self.assertEqual(BADGES["certs_missing"](self.sara), 1)
        r = self.client.get(reverse("leave_file", args=[req.pk, "certificate"]))
        self.assertEqual(r.status_code, 200)

    def test_files_are_private(self):
        self.apply(t=self.sl, start=timezone.localdate(), days=1)
        req = LeaveRequest.objects.get()
        flow.upload_certificate(req, self.sara, pdf_file())
        stranger = Employee.objects.create_user("x@corp.test", "x", first_name="Xavier", last_name="Other")
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(reverse("leave_file", args=[req.pk, "certificate"])).status_code, 403)
        self.assertEqual(self.client.get(req.get_absolute_url()).status_code, 403)

    # ------------------------------------------------------------ settings
    def test_settings_types_flow_and_holidays(self):
        self.client.force_login(self.hr)
        url = reverse("leave_settings")
        self.client.post(url + "?tab=types", {"name": "Exam leave", "code": "ex", "color": "teal",
                                              "days_per_year": 5, "count": "working", "paid": "on",
                                              "notice_days": 0, "carry_over": 0, "order": 9, "certificate_label": "Exam letter",
                                              "is_active": "on"})
        self.assertTrue(LeaveType.objects.filter(code="EX", days_per_year=5).exists())
        r = self.client.post(url + "?tab=flow", {"kind": "person", "label": "Director"})
        self.assertContains(r, "Choose the person")
        self.client.post(url + "?tab=flow", {"kind": "person", "person": self.hr.pk, "label": "Director"})
        last = LeaveFlowStep.objects.last()
        self.assertEqual((last.order, last.person), (3, self.hr))
        self.client.post(reverse("leave_flow_move", args=[last.pk, "up"]))
        self.assertEqual(list(LeaveFlowStep.objects.values_list("kind", flat=True)), ["supervisor", "person", "head"])
        self.client.post(url + "?tab=holidays", {"date": "2026-12-09", "name": "Independence", "every_year": "on"})
        self.assertTrue(PublicHoliday.objects.filter(name="Independence").exists())
        for tab in ("types", "flow", "holidays"):
            self.assertEqual(self.client.get(url + "?tab=" + tab).status_code, 200)
        # a type with requests is switched off, not deleted
        self.apply()
        self.client.force_login(self.hr)
        self.client.post(reverse("leave_settings_delete", args=["types", self.al.pk]))
        self.al.refresh_from_db()
        self.assertFalse(self.al.is_active)
        self.client.force_login(self.sara)
        self.assertEqual(self.client.get(url).status_code, 403)

    # ------------------------------------------------------------ pages
    def test_pages_and_export(self):
        self.apply()
        req = LeaveRequest.objects.get()
        self.client.force_login(self.sara)
        for name in ("my_leaves", "leave_approvals"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        r = self.client.get(reverse("employee_detail", args=[self.sara.pk]), follow=True)
        self.assertContains(r, "Leaves in")
        self.assertContains(r, req.number)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("leave_approvals")), req.number)
        self.assertContains(self.client.get(req.get_absolute_url()), "Waiting for you")
        self.client.force_login(self.hr)
        for name in ("leave_list", "leave_balances", "leave_certificates", "leave_record"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        r = self.client.get(reverse("leave_list") + f"?export=xlsx&year={req.start_date.year}")
        ws = load_workbook(BytesIO(r.content)).active
        self.assertEqual(ws.cell(row=5, column=1).value, req.number)
        r = self.client.post(reverse("leave_balances"), {"employee": self.sara.pk, "leave_type": self.al.pk,
                                                         "year": req.start_date.year, "days": "2",
                                                         "reason": "Overtime"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(flow.balance(self.sara, self.al, req.start_date.year)["adjusted"], 2)

    def test_hr_records_a_past_leave(self):
        self.client.force_login(self.hr)
        start = timezone.localdate() - timedelta(days=20)
        r = self.client.post(reverse("leave_record"), {"employee": self.sara.pk, "leave_type": self.al.pk,
                                                       "start": start, "end": start + timedelta(days=1)})
        req = LeaveRequest.objects.get()
        self.assertRedirects(r, req.get_absolute_url())
        self.assertEqual(req.employee, self.sara)

    def test_seed_runs(self):
        call_command("seed_leaves", stdout=StringIO(), stderr=StringIO())
        self.assertTrue(LeaveRequest.objects.exists())

    # ------------------------------------------------------------ calendar
    def test_calendar_shows_who_is_away_and_hides_the_type_from_colleagues(self):
        start = timezone.localdate() - timedelta(days=1)
        self.apply(t=self.sl, start=start, days=3)
        req = LeaveRequest.objects.get()
        req = flow.approve(req, self.boss)
        req = flow.approve(req, self.head)
        month = f"?month={timezone.localdate():%Y-%m}"
        url = reverse("leave_calendar") + month

        colleague = Employee.objects.create_user("c@corp.test", "x", first_name="Carol", last_name="Colleague",
                                                 department=self.dept)
        self.client.force_login(colleague)
        r = self.client.get(url)
        self.assertContains(r, "Sara S.")
        self.assertContains(r, "On leave")
        self.assertNotContains(r, "Sick leave")
        self.assertNotContains(r, req.get_absolute_url())

        outsider = Employee.objects.create_user("o@corp.test", "x", first_name="Omar", last_name="Out",
                                                department=Department.objects.create(name="Sales"))
        self.client.force_login(outsider)
        self.assertNotContains(self.client.get(url), "Sara S.")

        self.client.force_login(self.boss)  # her supervisor
        self.assertContains(self.client.get(url), "Sara S.")

        self.client.force_login(self.hr)
        r = self.client.get(url)
        self.assertContains(r, "Sick leave")
        self.assertContains(r, req.get_absolute_url())
        other = Department.objects.create(name="Finance")
        self.assertNotContains(self.client.get(url + f"&department={other.pk}"), "Sara S.")
        self.assertEqual(self.client.get(reverse("leave_calendar") + "?month=nonsense").status_code, 200)

    def test_calendar_pending_only_on_request(self):
        self.apply()
        month = f"?month={next_monday():%Y-%m}"
        self.client.force_login(self.hr)
        self.assertNotContains(self.client.get(reverse("leave_calendar") + month), "Sara S.")
        self.assertContains(self.client.get(reverse("leave_calendar") + month + "&pending=1"), "Sara S.")
        self.client.force_login(self.sara)  # her own waiting request is always shown
        self.assertContains(self.client.get(reverse("leave_calendar") + month), "Sara S.")
