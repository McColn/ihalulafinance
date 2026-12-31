import re
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.models import CompanySettings

from .models import Department, Employee, OtherDeduction
from .payroll import paye
from .phone import normalize_phone


# Hidden bookkeeping fields the browser always sends with the "other deductions" rows.
MGMT = {"deductions-TOTAL_FORMS": "0", "deductions-INITIAL_FORMS": "0"}


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


@override_settings(PHONE_COUNTRY_CODE="255")
class PhoneTests(TestCase):
    def test_forms_of_the_same_number_match(self):
        for raw in ["0712 345 678", "+255 712 345 678", "255712345678", "00255712345678", "712345678"]:
            self.assertEqual(normalize_phone(raw), "+255712345678", raw)
        self.assertEqual(normalize_phone("12"), "")


class SignInTests(TestCase):
    def setUp(self):
        self.user = Employee.objects.create_user("jane@corp.test", "S3cure-pass!", first_name="Jane",
                                                 last_name="Doe", phone="0712345678")

    def test_sign_in_with_email_or_phone(self):
        for identifier in ["jane@corp.test", "JANE@corp.test", "0712 345 678", "+255712345678"]:
            r = self.client.post(reverse("signin"), {"username": identifier, "password": "S3cure-pass!"})
            self.assertRedirects(r, reverse("signin_verify"), fetch_redirect_response=False, msg_prefix=identifier)
            code = re.search(r"code is: (\d{6})", mail.outbox[-1].body).group(1)
            r = self.client.post(reverse("signin_verify"), {"code": code})
            self.assertRedirects(r, reverse("home"), fetch_redirect_response=False, msg_prefix=identifier)
            self.client.logout()

    def test_wrong_password_and_inactive_account(self):
        r = self.client.post(reverse("signin"), {"username": "jane@corp.test", "password": "nope"})
        self.assertContains(r, "incorrect")
        self.user.is_active = False
        self.user.save()
        r = self.client.post(reverse("signin"), {"username": "jane@corp.test", "password": "S3cure-pass!"})
        self.assertContains(r, "inactive")

    def test_pages_need_sign_in(self):
        r = self.client.get(reverse("employee_list"))
        self.assertRedirects(r, reverse("signin") + "?next=" + reverse("employee_list"))


class EmployeeListTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.client.force_login(self.admin)
        self.hr = Department.objects.create(name="HR")
        self.eng = Department.objects.create(name="Engineering")
        Employee.objects.create_user("a@corp.test", first_name="Alice", last_name="Moshi", department=self.hr,
                                     date_joined=date(2024, 1, 10), phone="0711000001")
        Employee.objects.create_user("b@corp.test", first_name="Bob", last_name="Kimaro", department=self.eng,
                                     date_joined=date(2025, 6, 1), is_active=False)

    def names(self, **params):
        r = self.client.get(reverse("employee_list"), params)
        self.assertEqual(r.status_code, 200)
        return {e.first_name for e in r.context["page"].object_list}

    def test_filters(self):
        self.assertEqual(self.names(status="inactive"), {"Bob"})
        self.assertEqual(self.names(status="active"), {"Alice", "Ada"})
        self.assertEqual(self.names(department=self.hr.pk), {"Alice"})
        self.assertEqual(self.names(department="none"), {"Ada"})
        self.assertEqual(self.names(joined_from="2025-01-01", joined_to="2025-12-31"), {"Bob"})
        self.assertEqual(self.names(q="kimaro"), {"Bob"})
        self.assertEqual(self.names(q="0711 000 001"), {"Alice"})
        self.assertEqual(self.names(q="alice moshi"), {"Alice"})

    def test_partial_and_export(self):
        r = self.client.get(reverse("employee_list"), {"partial": 1, "status": "inactive"})
        self.assertTemplateUsed(r, "employees/_employee_results.html")
        self.assertTemplateNotUsed(r, "core/panel.html")
        r = self.client.get(reverse("employee_export"), {"status": "active"})
        self.assertEqual(r["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_bulk_status_skips_self(self):
        ids = list(Employee.objects.values_list("pk", flat=True))
        self.client.post(reverse("employee_bulk_status"), {"action": "deactivate", "ids": ids})
        self.assertTrue(Employee.objects.get(pk=self.admin.pk).is_active)
        self.assertEqual(Employee.objects.filter(is_active=True).count(), 1)


class EmployeeCrudTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.client.force_login(self.admin)
        self.role = make_role("Viewer", "employees.view_employee")

    def test_create_edit_toggle_delete(self):
        r = self.client.post(reverse("employee_add"), {**MGMT, 
            "first_name": "Neema", "last_name": "Mushi", "email": "Neema@Corp.test", "phone": "0755 123 456",
            "employment_type": "full_time", "date_joined": "2026-01-05", "is_active": "on",
            "roles": [self.role.pk], "password1": "Str0ng-Passw0rd", "password2": "Str0ng-Passw0rd",
        })
        e = Employee.objects.get(email="neema@corp.test")
        self.assertRedirects(r, e.get_absolute_url())
        self.assertEqual(e.phone, "+255755123456")
        self.assertTrue(e.employee_no.startswith("EMP-"))
        self.assertTrue(e.check_password("Str0ng-Passw0rd"))
        self.assertEqual(list(e.groups.all()), [self.role])

        r = self.client.post(reverse("employee_edit", args=[e.pk]), {**MGMT, 
            "first_name": "Neema", "last_name": "Massawe", "email": "neema@corp.test", "phone": "",
            "employment_type": "contract", "date_joined": "2026-01-05",
        })
        e.refresh_from_db()
        self.assertEqual((e.last_name, e.phone, e.is_active), ("Massawe", None, False))
        self.assertEqual(e.groups.count(), 0)

        self.client.post(reverse("employee_toggle_status", args=[e.pk]))
        e.refresh_from_db()
        self.assertTrue(e.is_active)

        self.client.post(reverse("employee_delete", args=[e.pk]))
        self.assertFalse(Employee.objects.filter(pk=e.pk).exists())

    def test_duplicate_email_and_phone_rejected(self):
        Employee.objects.create_user("x@corp.test", first_name="X", last_name="Y", phone="+255700111222")
        r = self.client.post(reverse("employee_add"), {**MGMT, 
            "first_name": "A", "last_name": "B", "email": "X@corp.test", "phone": "0700 111 222",
            "employment_type": "full_time", "date_joined": "2026-01-05",
        })
        self.assertIn("Another employee already uses this email address.", r.context["form"].errors["email"])
        self.assertIn("Another employee already uses this phone number.", r.context["form"].errors["phone"])

    def test_cannot_delete_or_deactivate_self(self):
        self.client.post(reverse("employee_delete", args=[self.admin.pk]))
        self.client.post(reverse("employee_toggle_status", args=[self.admin.pk]))
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)


class PermissionTests(TestCase):
    def setUp(self):
        self.boss = Employee.objects.create_superuser("boss@corp.test", "x", first_name="Big", last_name="Boss")
        self.hr_role = make_role("HR", "employees.view_employee", "employees.change_employee",
                                 "employees.manage_access", "accounts.view_role", "accounts.change_role")
        self.admin_role = make_role("Everything", *catalog_permissions().keys())
        self.hr = Employee.objects.create_user("hr@corp.test", "x", first_name="Hilda", last_name="R")
        self.hr.groups.add(self.hr_role)
        self.plain = Employee.objects.create_user("p@corp.test", "x", first_name="Paul", last_name="P")
        self.client.force_login(self.hr)

    def test_no_role_sees_only_own_profile(self):
        self.client.force_login(self.plain)
        self.assertRedirects(self.client.get(reverse("home")), reverse("dashboard"))
        self.assertEqual(self.client.get(reverse("employee_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("employee_detail", args=[self.plain.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("employee_detail", args=[self.hr.pk])).status_code, 403)

    def test_missing_permission_is_forbidden(self):
        self.assertEqual(self.client.get(reverse("employee_add")).status_code, 403)
        self.assertEqual(self.client.post(reverse("employee_delete", args=[self.plain.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("department_list")).status_code, 403)

    def test_cannot_change_superusers(self):
        self.assertEqual(self.client.get(reverse("employee_edit", args=[self.boss.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("employee_set_password", args=[self.boss.pk]),
                                          {"new_password1": "Hijack-123!", "new_password2": "Hijack-123!"}).status_code, 403)

    def test_cannot_assign_role_with_more_power(self):
        r = self.client.get(reverse("employee_edit", args=[self.plain.pk]))
        offered = set(r.context["form"].fields["roles"].queryset)
        self.assertIn(self.hr_role, offered)
        self.assertNotIn(self.admin_role, offered)
        self.assertNotIn("is_superuser", r.context["form"].fields)

    def test_role_editor_cannot_grant_what_they_lack(self):
        self.client.post(reverse("role_edit", args=[self.hr_role.pk]), {
            "name": "HR", "permissions": ["employees.view_employee", "employees.delete_employee", "accounts.delete_role"],
        })
        keys = {p.codename for p in self.hr_role.permissions.all()}
        self.assertNotIn("delete_employee", keys)
        self.assertNotIn("delete_role", keys)
        self.assertIn("view_employee", keys)
        # Unticking is limited to permissions the editor holds; that one was held, so it was removed.
        self.assertNotIn("change_employee", keys)


class DepartmentTests(TestCase):
    def setUp(self):
        self.client.force_login(Employee.objects.create_superuser("a@corp.test", "x", first_name="A", last_name="B"))

    def test_crud(self):
        r = self.client.get(reverse("department_add"), HTTP_X_REQUESTED_WITH="fetch")
        self.assertTemplateUsed(r, "employees/_department_form.html")
        self.client.post(reverse("department_add"), {"name": "Finance", "code": "fin", "color": "green"})
        d = Department.objects.get(name="Finance")
        self.assertEqual(d.code, "FIN")
        r = self.client.post(reverse("department_add"), {"name": "finance", "color": "green"})
        self.assertContains(r, "already exists")
        e = Employee.objects.create_user("e@corp.test", first_name="E", last_name="F", department=d)
        self.client.post(reverse("department_delete", args=[d.pk]))
        e.refresh_from_db()
        self.assertIsNone(e.department)


class PageRenderTests(TestCase):
    """Every page renders for an administrator with data present."""

    def test_pages(self):
        call_command("seed_demo", count=12, stdout=StringIO())
        admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="A", last_name="B")
        self.client.force_login(admin)
        e = Employee.objects.filter(email__endswith="@example.com").first()
        role = Role.objects.first()
        for url in [reverse("employee_list"), reverse("employee_add"), reverse("employee_detail", args=[e.pk]),
                    reverse("employee_edit", args=[e.pk]), reverse("department_list"), reverse("department_add"),
                    reverse("role_list"), reverse("role_add"), reverse("role_edit", args=[role.pk]),
                    reverse("password_change"), reverse("company_settings"), reverse("employee_list") + "?status=active&sort=-joined&page=2"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.logout()
        for url in [reverse("signin"), reverse("password_reset"), reverse("password_reset_done")]:
            self.assertEqual(self.client.get(url).status_code, 200, url)


class ContractTests(TestCase):
    def setUp(self):
        self.client.force_login(Employee.objects.create_superuser("a@corp.test", "x", first_name="A", last_name="B"))
        today = date.today()
        self.today = today

        def make(name, end):
            return Employee.objects.create_user(f"{name}@corp.test", first_name=name, last_name="X",
                                                contract_start=today - timedelta(days=200), contract_end=end)
        make("Expired", today - timedelta(days=3))
        make("Soon", today + timedelta(days=10))
        make("Later", today + timedelta(days=200))
        make("Open", None)

    def names(self, **params):
        r = self.client.get(reverse("employee_list"), params)
        return {e.first_name for e in r.context["page"].object_list}

    def test_contract_states(self):
        info = Employee.objects.get(first_name="Expired").contract_info(30)
        self.assertEqual((info.state, info.label, info.days_overdue), ("expired", "Expired 3 days ago", 3))
        self.assertEqual(Employee.objects.get(first_name="Soon").contract_info(30).state, "expiring")
        self.assertEqual(Employee.objects.get(first_name="Soon").contract_info(5).state, "active")
        self.assertEqual(Employee.objects.get(first_name="Open").contract_info(30).state, "none")

    def test_contract_filters_and_stats(self):
        self.assertEqual(self.names(contract="expired"), {"Expired"})
        self.assertEqual(self.names(contract="expiring"), {"Soon"})
        self.assertEqual(self.names(contract="active"), {"Later"})
        self.assertEqual(self.names(contract="none"), {"Open", "A"})
        ordered = [e.first_name for e in
                   self.client.get(reverse("employee_list"), {"sort": "contract"}).context["page"].object_list]
        self.assertEqual(ordered[:3], ["Expired", "Soon", "Later"])
        stats = {s["label"]: s["value"] for s in self.client.get(reverse("employee_list")).context["stats"]}
        self.assertEqual((stats["Contracts expiring"], stats["Contracts expired"]), (1, 1))

    def test_alert_days_come_from_company_settings(self):
        company = CompanySettings.load()
        company.contract_alert_days = 365
        company.save()
        self.assertEqual(self.names(contract="expiring"), {"Soon", "Later"})

    def test_form_validates_dates(self):
        r = self.client.post(reverse("employee_add"), {**MGMT, 
            "first_name": "N", "last_name": "M", "email": "n@corp.test", "employment_type": "contract",
            "date_joined": "2026-01-05", "contract_start": "2026-06-01", "contract_end": "2026-01-01",
        })
        self.assertIn("The due date must be after the start date.", r.context["form"].errors["contract_end"])
        self.client.post(reverse("employee_add"), {**MGMT, 
            "first_name": "N", "last_name": "M", "email": "n@corp.test", "employment_type": "contract",
            "date_joined": "2026-01-05", "contract_end": "2027-01-04",
        })
        e = Employee.objects.get(email="n@corp.test")
        self.assertEqual((e.contract_start, e.contract_info().duration), (date(2026, 1, 5), "1 year"))


class CompanySettingsTests(TestCase):
    def test_edit_and_permission(self):
        plain = Employee.objects.create_user("p@corp.test", "x", first_name="P", last_name="Q")
        self.client.force_login(plain)
        self.assertEqual(self.client.get(reverse("company_settings")).status_code, 403)
        plain.groups.add(make_role("Admin", "core.change_companysettings"))
        r = self.client.post(reverse("company_settings"), {
            "name": "Acme Ltd", "motto": "Built to last", "contract_alert_days": 45, "email": "info@acme.test",
            "currency": "tzs", "nssf_rate": "10", "nhif_rate": "3", "heslb_rate": "15",
            "employer_nssf_rate": "10", "employer_nhif_rate": "3", "sdl_rate": "3.5", "wcf_rate": "0.5",
            "budget_start_month": "7", "budget_months": "12",
        })
        self.assertRedirects(r, reverse("company_settings"))
        company = CompanySettings.load()
        self.assertEqual((company.name, company.motto, company.contract_alert_days), ("Acme Ltd", "Built to last", 45))
        page = self.client.get(reverse("profile"), follow=True)
        self.assertContains(page, "Acme Ltd")
        self.assertContains(page, "Built to last")
        self.assertContains(page, "Company settings")  # sidebar entry


class SalaryTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.worker = Employee.objects.create_user(
            "w@corp.test", "x", first_name="Wema", last_name="Kweka", gross_salary=Decimal("1000000"),
            deduct_nssf=True, deduct_paye=True, deduct_nhif=True, deduct_heslb=False)

    def test_paye_bands(self):
        self.assertEqual(paye(250000), 0)
        self.assertEqual(paye(500000), Decimal("18400.00"))     # 8% of 230,000
        self.assertEqual(paye(950000), Decimal("115500.00"))    # 68,000 + 25% of 190,000
        self.assertEqual(paye(2000000), Decimal("428000.00"))   # 128,000 + 30% of 1,000,000

    def test_breakdown_and_take_home(self):
        OtherDeduction.objects.create(employee=self.worker, name="SACCOS", kind="percent", value=Decimal("2"))
        OtherDeduction.objects.create(employee=self.worker, name="Advance", kind="amount", value=Decimal("10000"))
        s = self.worker.salary_breakdown()
        amounts = {line.name: line.amount for line in s.lines}
        self.assertEqual(amounts, {"NSSF": Decimal("100000.00"), "PAYE": Decimal("95500.00"), "NHIF": Decimal("30000.00"),
                                   "SACCOS": Decimal("20000.00"), "Advance": Decimal("10000.00")})
        self.assertEqual(s.total, Decimal("255500.00"))
        self.assertEqual(s.net, Decimal("744500.00"))  # taxable 870,000 = gross - NSSF - NHIF
        self.worker.deduct_heslb = True
        self.assertEqual(self.worker.salary_breakdown().net, Decimal("594500.00"))  # less 15% HESLB

    def test_form_saves_salary_and_other_deductions(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("employee_edit", args=[self.worker.pk]), {
            "first_name": "Wema", "last_name": "Kweka", "email": "w@corp.test", "employment_type": "full_time",
            "date_joined": "2026-01-05", "is_active": "on", "gross_salary": "800000",
            "deduct_nssf": "on", "deduct_heslb": "on",
            "deductions-TOTAL_FORMS": "3", "deductions-INITIAL_FORMS": "0",
            "deductions-0-name": "SACCOS", "deductions-0-kind": "percent", "deductions-0-value": "5",
            "deductions-1-name": "Loan", "deductions-1-kind": "amount", "deductions-1-value": "25000",
            "deductions-2-name": "Removed", "deductions-2-kind": "amount", "deductions-2-value": "1",
            "deductions-2-DELETE": "on",
        })
        self.assertRedirects(r, self.worker.get_absolute_url())
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.gross_salary, Decimal("800000"))
        self.assertEqual((self.worker.deduct_nssf, self.worker.deduct_paye, self.worker.deduct_heslb,
                          self.worker.deduct_nhif), (True, False, True, False))
        self.assertEqual(list(self.worker.other_deductions.values_list("name", flat=True)), ["SACCOS", "Loan"])

        page = self.client.get(self.worker.get_absolute_url())
        # 800,000 - NSSF 80,000 - HESLB 120,000 - SACCOS 40,000 - Loan 25,000
        self.assertEqual(page.context["salary"].net, Decimal("535000.00"))
        self.assertContains(page, "535,000")

    def test_bad_deduction_rejected(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("employee_edit", args=[self.worker.pk]), {
            "first_name": "Wema", "last_name": "Kweka", "email": "w@corp.test", "employment_type": "full_time",
            "date_joined": "2026-01-05", "gross_salary": "800000",
            "deductions-TOTAL_FORMS": "1", "deductions-INITIAL_FORMS": "0",
            "deductions-0-name": "Odd", "deductions-0-kind": "percent", "deductions-0-value": "150",
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "A percentage cannot be more than 100.")
        self.assertFalse(self.worker.other_deductions.exists())

    def test_who_can_see_and_edit_salary(self):
        url = self.worker.get_absolute_url()
        self.client.force_login(self.worker)  # own profile: visible
        self.assertContains(self.client.get(url), "Take-home pay")

        viewer = Employee.objects.create_user("v@corp.test", "x", first_name="V", last_name="W")
        viewer.groups.add(make_role("Viewer", "employees.view_employee", "employees.change_employee"))
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get(url), "Take-home pay")
        form_page = self.client.get(reverse("employee_edit", args=[self.worker.pk]))
        self.assertNotIn("gross_salary", form_page.context["form"].fields)
        # Saving without salary rights leaves the salary alone.
        self.client.post(reverse("employee_edit", args=[self.worker.pk]), {
            "first_name": "Wema", "last_name": "K", "email": "w@corp.test", "employment_type": "full_time",
            "date_joined": "2026-01-05", "is_active": "on"})
        self.worker.refresh_from_db()
        self.assertEqual((self.worker.last_name, self.worker.gross_salary), ("K", Decimal("1000000.00")))

        payroll = Employee.objects.create_user("pay@corp.test", "x", first_name="P", last_name="R")
        payroll.groups.add(make_role("Payroll", "employees.view_employee", "employees.view_salary"))
        self.client.force_login(payroll)
        self.assertContains(self.client.get(url), "Take-home pay")


class LoginAsTests(TestCase):
    """The row "more" menu and logging in as another employee."""

    def setUp(self):
        mk = lambda email, first, **kw: Employee.objects.create_user(email, "x", first_name=first, last_name="T", **kw)
        self.hr = mk("hr@corp.test", "Hana")
        self.hr.groups.add(make_role("HR", "employees.view_employee", "employees.change_employee",
                                     "employees.impersonate"))
        self.worker = mk("w@corp.test", "Wema")
        self.boss = mk("boss@corp.test", "Bosco", is_superuser=True)
        self.gone = mk("gone@corp.test", "Gone", is_active=False)
        self.plain = mk("p@corp.test", "Pili")
        self.plain.groups.add(make_role("Viewer", "employees.view_employee"))

    def test_row_menu_lists_actions(self):
        self.client.force_login(self.hr)
        page = self.client.get(reverse("employee_list")).content.decode()
        self.assertIn("data-dropdown-float", page)
        self.assertIn(reverse("login_as", args=[self.worker.pk]), page)
        self.assertIn(reverse("employee_toggle_status", args=[self.worker.pk]), page)
        self.assertNotIn(reverse("login_as", args=[self.boss.pk]), page)  # superusers: only by a superuser
        self.assertNotIn(reverse("login_as", args=[self.gone.pk]), page)  # inactive
        self.assertNotIn(reverse("login_as", args=[self.hr.pk]), page)  # yourself
        # Without the permission there is no "Log in as".
        self.client.force_login(self.plain)
        self.assertNotIn("/login-as/", self.client.get(reverse("employee_list")).content.decode())

    def test_log_in_as_and_back(self):
        self.client.force_login(self.hr)
        r = self.client.post(reverse("login_as", args=[self.worker.pk]))
        self.assertRedirects(r, reverse("home"), fetch_redirect_response=False)
        r = self.client.get(reverse("profile"), follow=True)
        self.assertEqual(r.context["user"], self.worker)
        self.assertEqual(r.context["impersonator"], self.hr)
        self.assertContains(r, "Back to my account")
        # No password changes and no second login-as while acting as someone.
        self.assertRedirects(self.client.get(reverse("password_change")), reverse("profile"), fetch_redirect_response=False)
        self.assertEqual(self.client.post(reverse("login_as", args=[self.plain.pk])).status_code, 403)
        # Back to the real account.
        r = self.client.post(reverse("login_as_stop"))
        self.assertRedirects(r, self.worker.get_absolute_url(), fetch_redirect_response=False)
        r = self.client.get(reverse("profile"), follow=True)
        self.assertEqual(r.context["user"], self.hr)
        self.assertNotIn("impersonator", r.context)

    def test_changes_and_sign_outs_are_recorded(self):
        import time
        from core.middleware import SESSION_KEY as LAST

        def start():
            self.client.force_login(self.hr)
            self.client.post(reverse("login_as", args=[self.worker.pk]))
        by = f"as w@corp.test (pk {self.worker.pk}) by pk {self.hr.pk}"
        start()
        with self.assertLogs("accounts.impersonate", "INFO") as logs:
            self.client.post(reverse("password_reset"), {"email": "typed@corp.test"})
            self.client.get(reverse("profile"), follow=True)  # looking is not a change
            self.client.post(reverse("session_ping"))
            self.client.post(reverse("signout"))
        self.assertEqual(len(logs.output), 2, logs.output)
        self.assertIn(f"POST {reverse('password_reset')} [password_reset] status", logs.output[0])
        self.assertIn(by, logs.output[0])
        self.assertNotIn("typed@corp.test", logs.output[0])
        self.assertIn("signed out while logged in " + by, logs.output[1])
        start()
        session = self.client.session
        session[LAST] = time.time() - 100000
        session.save()
        with self.settings(IDLE_TIMEOUT_MINUTES=10), self.assertLogs("accounts.impersonate", "INFO") as logs:
            self.client.get(reverse("profile"))
        self.assertIn("signed out while logged in " + by, logs.output[0])
        self.client.force_login(self.hr)  # as yourself: nothing is recorded
        with self.assertNoLogs("accounts.impersonate", "INFO"):
            self.client.post(reverse("password_reset"), {"email": "typed@corp.test"})
            self.client.post(reverse("signout"))

    def test_refused_cases(self):
        self.client.force_login(self.plain)
        self.assertEqual(self.client.post(reverse("login_as", args=[self.worker.pk])).status_code, 403)
        self.client.force_login(self.hr)
        for target in (self.boss, self.gone, self.hr):
            self.assertEqual(self.client.post(reverse("login_as", args=[target.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("login_as", args=[self.worker.pk])).status_code, 405)
        # A superuser may log in as another superuser.
        boss2 = Employee.objects.create_user("b2@corp.test", "x", first_name="Ben", last_name="T", is_superuser=True)
        self.client.force_login(boss2)
        self.client.post(reverse("login_as", args=[self.boss.pk]))
        self.assertEqual(self.client.get(reverse("profile"), follow=True).context["user"], self.boss)

    def test_back_fails_safe_if_the_real_account_lost_the_right(self):
        self.client.force_login(self.hr)
        self.client.post(reverse("login_as", args=[self.worker.pk]))
        self.hr.groups.clear()
        r = self.client.post(reverse("login_as_stop"))
        self.assertRedirects(r, reverse("signin"), fetch_redirect_response=False)
        self.assertFalse(self.client.get(reverse("profile"), follow=True).wsgi_request.user.is_authenticated)
