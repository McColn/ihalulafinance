from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import Role
from accounts.permissions import catalog_permissions

from .models import ActingAssignment, Department, Employee

LEAD = ("employees.view_employee", "employees.change_employee", "employees.export_employee", "employees.view_department")


class HeadScopeTests(TestCase):
    """A head of department opens and changes their own people only."""

    def setUp(self):
        self.ops = Department.objects.create(name="Operations")
        self.sales = Department.objects.create(name="Sales")
        self.director = self.person("Dora", None)
        self.head = self.person("Hawa", self.ops, manager=self.director)
        self.ops.head = self.head
        self.ops.save()
        self.juma = self.person("Juma", self.ops, manager=self.head)
        self.neema = self.person("Neema", self.sales, manager=self.head)
        self.allow(self.head, *LEAD)
        self.client.force_login(self.head)

    def person(self, name, department, **extra):
        return Employee.objects.create_user(f"{name}@corp.test".lower(), "x", first_name=name, last_name="Test",
                                            department=department, **extra)

    def allow(self, user, *keys):
        perms = catalog_permissions()
        role = Role.objects.create(name=f"Role {Role.objects.count()}")
        role.permissions.set([perms[k] for k in keys])
        user.groups.add(role)

    def names(self, **params):
        r = self.client.get(reverse("employee_list"), params)
        self.assertEqual(r.status_code, 200)
        return {e.first_name for e in r.context["page"].object_list}

    def test_list_search_and_filters(self):
        self.assertEqual(self.names(), {"Hawa", "Juma"})
        self.assertEqual(self.names(q="neema"), set())
        self.assertEqual(self.names(department=self.sales.pk), set())
        self.assertEqual(self.names(department="none"), set())
        self.assertEqual(self.names(partial="1"), {"Hawa", "Juma"})
        r = self.client.get(reverse("employee_list"))
        self.assertEqual(r.context["stats"][0]["value"], 2)
        self.assertEqual(list(r.context["departments"]), [self.ops])
        self.assertNotContains(r, "Sales")

    def test_excel(self):
        r = self.client.get(reverse("employee_export"), {"department": ""})
        cells = {str(c) for sheet in load_workbook(BytesIO(r.content)) for row in sheet.values for c in row}
        self.assertTrue(any("Juma" in c for c in cells))
        self.assertFalse(any("Neema" in c for c in cells))

    def test_profiles(self):
        for person, code in ((self.juma, 200), (self.head, 200), (self.neema, 403), (self.director, 403)):
            self.assertEqual(self.client.get(person.get_absolute_url()).status_code, code, person)
            self.assertEqual(self.client.get(reverse("employee_edit", args=[person.pk])).status_code, code, person)
        self.assertEqual(self.client.get(reverse("signature_image", args=[self.neema.pk])).status_code, 403)
        # Their own page names their manager and reports, without links they cannot open.
        page = self.client.get(self.head.get_absolute_url())
        self.assertContains(page, "Neema Test")
        self.assertContains(page, f'href="{self.juma.get_absolute_url()}"')
        for person in (self.neema, self.director):
            self.assertNotContains(page, f'href="{person.get_absolute_url()}"')

    def test_changes_to_other_departments_are_refused(self):
        self.allow(self.head, "employees.delete_employee", "employees.manage_access")
        for name in ("employee_toggle_status", "employee_delete", "employee_set_password"):
            r = self.client.post(reverse(name, args=[self.neema.pk]), {"new_password1": "Zq9!zzkk", "new_password2": "Zq9!zzkk"})
            self.assertEqual(r.status_code, 403, name)
        self.client.post(reverse("employee_bulk_status"), {"action": "deactivate", "ids": [self.juma.pk, self.neema.pk]})
        self.neema.refresh_from_db()
        self.juma.refresh_from_db()
        self.assertTrue(self.neema.is_active)
        self.assertTrue(self.neema.check_password("x"))
        self.assertFalse(self.juma.is_active)

    def test_edit_keeps_people_in_the_department(self):
        url = reverse("employee_edit", args=[self.juma.pk])
        data = {"first_name": "Juma", "last_name": "Mpya", "email": self.juma.email, "employment_type": "full_time",
                "date_joined": "2026-01-01", "is_active": "on"}
        for department in (self.sales.pk, ""):
            r = self.client.post(url, {**data, "department": department})
            self.assertIn("department", r.context["form"].errors)
        self.assertRedirects(self.client.post(url, {**data, "department": self.ops.pk}), self.juma.get_absolute_url())
        self.juma.refresh_from_db()
        self.assertEqual((self.juma.last_name, self.juma.department), ("Mpya", self.ops))

    def test_departments_page_links_only_their_own(self):
        r = self.client.get(reverse("department_list"))
        self.assertContains(r, f"?department={self.ops.pk}")
        self.assertNotContains(r, f"?department={self.sales.pk}")

    def test_two_departments(self):
        self.sales.head = self.head
        self.sales.save()
        self.assertEqual(self.names(), {"Hawa", "Juma", "Neema"})

    def test_a_head_standing_in_for_another(self):
        self.sales.head = self.neema
        self.sales.save()
        today = timezone.localdate()
        ActingAssignment.objects.create(leader=self.neema, acting=self.head, start_date=today, end_date=today)
        self.assertEqual(self.names(), {"Hawa", "Juma", "Neema"})

    def test_directors_hr_and_people_without_a_department_to_head_see_all(self):
        everyone = {"Dora", "Hawa", "Juma", "Neema"}
        self.allow(self.neema, "employees.view_employee")
        self.client.force_login(self.neema)
        self.assertEqual(self.names(), everyone)
        for right in ("leaves.view_all_leaves", "payments.view_all_requests"):
            self.head.groups.clear()
            self.allow(self.head, *LEAD, right)
            self.client.force_login(self.head)
            self.assertEqual(self.names(), everyone)

    def test_heading_a_department_gives_no_permission(self):
        self.head.groups.clear()
        self.assertEqual(self.client.get(reverse("employee_list")).status_code, 403)
        self.assertEqual(self.client.get(self.juma.get_absolute_url()).status_code, 403)

    def test_profile_asks_to_sign_in(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.juma.get_absolute_url()).status_code, 302)
