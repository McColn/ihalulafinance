from django.test import TestCase
from django.urls import reverse

from employees.models import Employee


class SidebarTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.client.force_login(self.admin)

    def open_sections(self, url):
        r = self.client.get(url)
        return {g["key"] for g in r.context["nav_menu"] if g["active"]}, r

    def test_only_the_current_section_starts_open(self):
        open_keys, r = self.open_sections(reverse("employee_list"))
        self.assertEqual(open_keys, {"employees"})
        html = r.content.decode()
        self.assertIn('aria-controls="submenu-employees"', html)
        self.assertIn('<ul class="submenu" id="submenu-settings" hidden>', html)
        self.assertNotIn('<ul class="submenu" id="submenu-employees" hidden>', html)
        self.assertEqual(self.open_sections(reverse("department_list"))[0], {"settings"})

    def test_sidebar_order_starts_with_daily_work(self):
        keys = [g["key"] for g in self.client.get(reverse("dashboard")).context["nav_menu"]]
        self.assertEqual(keys[:4], ["me", "leaves", "requests", "treasury"])
        self.assertIn("dashboard", keys[4:])

    def test_own_profile_opens_my_space(self):
        self.assertEqual(self.open_sections(reverse("employee_detail", args=[self.admin.pk]))[0], {"me"})
        other = Employee.objects.create_user("o@corp.test", "x", first_name="Oth", last_name="Er")
        self.assertEqual(self.open_sections(reverse("employee_detail", args=[other.pk]))[0], {"employees"})


class MoneyFieldTests(TestCase):
    def setUp(self):
        self.client.force_login(
            Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin"))

    def test_commas_are_accepted_and_shown(self):
        from decimal import Decimal

        from core.forms import MoneyField, MoneyInput
        self.assertEqual(MoneyField().clean("1,250,000.50"), Decimal("1250000.50"))
        self.assertEqual(MoneyInput().format_value(Decimal("1250000.00")), "1,250,000")
        self.assertEqual(MoneyInput().format_value("2500.5"), "2,500.50")

    def test_employee_salary_inputs_use_separators(self):
        r = self.client.get(reverse("employee_add"))
        html = r.content.decode()
        self.assertIn('name="gross_salary"', html)
        self.assertRegex(html, r'<input type="text" name="gross_salary"[^>]*data-money')


class DashboardTests(TestCase):
    def setUp(self):
        from datetime import date

        from employees.models import Department

        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.ops = Department.objects.create(name="Operations", code="OPS")
        self.fin = Department.objects.create(name="Finance", code="FIN")
        today = date.today()
        for i in range(3):
            Employee.objects.create_user(f"o{i}@corp.test", "x", first_name="O", last_name=str(i),
                                         department=self.ops, date_joined=today)
        Employee.objects.create_user("f@corp.test", "x", first_name="F", last_name="F", department=self.fin,
                                     is_active=False)

    def test_home_lands_on_the_dashboard(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(reverse("home")), reverse("dashboard"))

    def test_people_numbers_and_shares(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        people = r.context["people"]
        self.assertEqual([s["value"] for s in people["stats"]], [5, 4, 1])  # admin has no department
        cards = {c["name"]: c for c in people["departments"]}
        self.assertEqual(cards["Operations"]["count"], 3)
        self.assertEqual(cards["Operations"]["share_label"], "60%")
        self.assertEqual(cards["No department"]["count"], 1)
        self.assertEqual(sum(s["value"] for s in people["slices"]), 5)
        self.assertTrue(all(s["paths"] for s in people["slices"]))
        self.assertGreaterEqual(people["joined"][-1]["value"], 3)
        html = r.content.decode()
        self.assertIn("Employees per department", html)
        self.assertIn('class="donut"', html)
        self.assertIn(f'href="{reverse("employee_list")}?department={self.ops.pk}"', html)

    def test_colours_follow_the_department_and_fold_past_eight(self):
        from employees.models import Department

        from .dashboard import MAX_SLICES, OTHER, PALETTE

        for i in range(10):
            d = Department.objects.create(name=f"Unit {i:02d}")
            for j in range(i + 1):
                Employee.objects.create_user(f"u{i}-{j}@corp.test", "x", first_name="U", last_name=str(j), department=d)
        self.client.force_login(self.admin)
        people = self.client.get(reverse("dashboard")).context["people"]
        self.assertEqual(len(people["slices"]), MAX_SLICES)
        self.assertEqual(people["slices"][-1]["color"], OTHER)
        colours = [s["color"] for s in people["slices"][:-1]]
        self.assertEqual(colours, PALETTE[:MAX_SLICES - 1])  # fixed order, never cycled
        self.assertEqual(sum(s["value"] for s in people["slices"]), people["total"])

    def test_single_department_draws_a_full_ring(self):
        from .dashboard import donut

        slices = donut([{"value": 4}])
        self.assertEqual(len(slices[0]["paths"]), 2)

    def test_plain_staff_see_no_company_numbers(self):
        plain = Employee.objects.get(email="o0@corp.test")
        self.client.force_login(plain)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("people", r.context)
        self.assertNotIn("payroll", r.context)
        self.assertNotIn("Employees per department", r.content.decode())
        labels = [t["label"] for t in r.context["tasks"]]
        self.assertIn("Unread notifications", labels)
        self.assertNotIn("Approvals waiting for you", labels)

    def test_sidebar_dashboard_follows_daily_work(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("dashboard"))
        menu = {g["key"]: g for g in r.context["nav_menu"]}
        self.assertEqual(list(menu)[:5], ["me", "leaves", "requests", "treasury", "dashboard"])
        self.assertTrue(menu["dashboard"]["active"])

    def test_nice_axis_max(self):
        from .dashboard import compact, nice_max

        self.assertEqual(nice_max(0), 4)
        self.assertEqual(nice_max(3), 4)
        self.assertEqual(nice_max(7), 8)
        self.assertEqual(nice_max(23), 24)
        self.assertEqual(nice_max(4_100_000, whole=False), 5_000_000)
        self.assertEqual(compact(12_400_000), "12.4M")
        self.assertEqual(compact(2500), "2.5K")



class SeedApprovalsTests(TestCase):
    def test_every_tab_has_something(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command("seed_approvals", stdout=out)
        director = Employee.objects.get(email="director@example.com")
        self.client.force_login(director)
        new = self.client.get(reverse("approvals")).context
        self.assertEqual(len(new["requests"]), 3)  # to approve
        self.assertNotIn("ready", new)  # approved requests are paid by the accountant, not here
        self.assertEqual(len(new["pending_payments"]), 3)  # net, PAYE, NSSF
        from finance.models import Expense
        self.assertTrue(Expense.objects.filter(source="request", title__startswith="Office cleaning").exists())
        self.assertTrue(Expense.objects.filter(category="nhif").exists())  # released payroll payment
        self.assertFalse(Expense.objects.filter(category="paye").exists())  # sent, not released yet
        self.assertEqual(len(new["pending"]), 1)
        self.assertGreater(new["with_accountant"], 0)
        kinds = lambda tab: {r["kind"] for r in self.client.get(reverse("approvals"), {"tab": tab}).context[tab]}
        self.assertEqual(kinds("approved"), {"request", "payment", "payroll"})
        self.assertEqual(kinds("cancelled"), {"request", "payment", "payroll"})
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("seed_approvals", stdout=out)
        call_command("seed_approvals", "--reset", stdout=out)  # makes them again
        self.assertEqual(len(self.client.get(reverse("approvals")).context["requests"]), 3)


class LanguageTests(TestCase):
    """English and Swahili: the switch, the profile setting and the translated pages."""

    def setUp(self):
        from django.utils import translation
        self.addCleanup(translation.activate, "en")
        self.admin = Employee.objects.create_superuser("lang@corp.test", "x", first_name="Lugha", last_name="Test")

    def test_english_by_default(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('<html lang="en"', html)
        self.assertIn("Sign out", html)

    def test_switch_saves_profile_and_cookie(self):
        from django.conf import settings
        self.client.force_login(self.admin)
        r = self.client.post(reverse("set_language"), {"language": "sw", "next": reverse("employee_list")})
        self.assertRedirects(r, reverse("employee_list"), fetch_redirect_response=False)
        self.assertEqual(r.cookies[settings.LANGUAGE_COOKIE_NAME].value, "sw")
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.language, "sw")
        html = self.client.get(reverse("employee_list")).content.decode()
        self.assertIn('<html lang="sw"', html)
        self.assertIn("Toka", html)          # Sign out
        self.assertIn("Wafanyakazi", html)   # Employees

    def test_profile_language_follows_the_person(self):
        self.admin.language = "sw"
        self.admin.save()
        self.client.force_login(self.admin)  # new browser, no cookie
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('<html lang="sw"', html)

    def test_unknown_language_and_outside_next_are_ignored(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("set_language"), {"language": "fr", "next": "https://evil.example/"})
        self.assertEqual(r["Location"], "/")
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.language, "")

    def test_sign_in_page_can_switch_before_signing_in(self):
        self.client.post(reverse("set_language"), {"language": "sw", "next": "/"})
        html = self.client.get(reverse("signin")).content.decode()
        self.assertIn('<html lang="sw"', html)
        self.assertIn("Ingia", html)

    def test_messages_and_js_texts_are_translated(self):
        from django.utils import translation
        from core.js_texts import catalog
        from core.middleware import idle_message
        with translation.override("sw"):
            self.assertIn("Umetolewa", idle_message())
            self.assertEqual(catalog()["Show less"], "Onyesha machache")
        with translation.override("en"):
            self.assertEqual(catalog()["Show less"], "Show less")

    def test_every_text_has_swahili(self):
        """Run `python manage.py translations` and fill in locale/sw/LC_MESSAGES/django.po if this fails."""
        from django.conf import settings
        from core.management.commands.translations import find_texts, read_po
        import os
        po = os.path.join(settings.BASE_DIR, "locale", "sw", "LC_MESSAGES", "django.po")
        existing, _ = read_po(po)
        missing = sorted(m for m in find_texts(str(settings.BASE_DIR)) if not existing.get(m))
        self.assertEqual(missing, [])
