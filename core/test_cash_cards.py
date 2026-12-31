from datetime import date
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse

from accounts.models import Role
from accounts.permissions import catalog_permissions
from employees.models import Employee
from finance.models import Expense, Income

from .dashboard import cash_section


class CashCardTests(TestCase):
    """The money in and out cards on the dashboard."""

    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        for day, amount in ((date(2026, 5, 2), 900), (date(2026, 5, 31), 100), (date(2026, 4, 30), 5000),
                            (date(2025, 5, 2), 70000)):
            Income.objects.create(date=day, category="sales", title="Sale", received_from="Client", amount=D(amount))
        for day, amount in ((date(2026, 5, 3), 1500), (date(2026, 4, 1), 2000), (date(2025, 12, 31), 40000)):
            Expense.objects.create(date=day, category="supplies", title="Paper", amount=D(amount))

    def person(self, *keys):
        perms = catalog_permissions()
        role = Role.objects.create(name="Role " + " ".join(keys))
        role.permissions.set([perms[k] for k in keys])
        user = Employee.objects.create_user(f"p{Employee.objects.count()}@corp.test", "x", first_name="P", last_name="Q")
        user.groups.add(role)
        return Employee.objects.get(pk=user.pk)

    def test_month_and_year_totals(self):
        cards = cash_section(self.admin, date(2026, 5, 15))
        self.assertEqual([c["value"] for c in cards], [1000, 1500, -500, 2500])
        self.assertEqual([c["note"] for c in cards], ["Last month: 5K", "Last month: 2K",
                                                      "more went out than came in", "In 6K · Out 3.5K"])

    def test_last_month_of_january_is_december(self):
        cards = cash_section(self.admin, date(2026, 1, 10))
        self.assertEqual([c["note"] for c in cards][:3], ["Last month: 0", "Last month: 40K", "money in and out are equal"])

    def test_cards_open_the_cash_flow_with_the_same_total(self):
        self.client.force_login(self.admin)
        cards = cash_section(self.admin, date(2026, 5, 15))
        pages = [self.client.get(c["url"]).context for c in cards]
        self.assertEqual(pages[0]["total_in"], cards[0]["value"])
        self.assertEqual(pages[1]["total_out"], cards[1]["value"])
        for page, card in zip(pages[2:], cards[2:]):
            self.assertEqual(page["total_in"] - page["total_out"], card["value"])

    def test_each_side_needs_its_permission(self):
        day = date(2026, 5, 15)
        self.assertEqual([c["value"] for c in cash_section(self.person("finance.view_income"), day)], [1000])
        self.assertEqual([c["value"] for c in cash_section(self.person("finance.view_expense"), day)], [1500])
        self.assertIsNone(cash_section(self.person(), day))

    def test_page_shows_the_cards_only_to_those_allowed(self):
        for user, seen in ((self.admin, True), (self.person(), False)):
            self.client.force_login(user)
            r = self.client.get(reverse("dashboard"))
            self.assertEqual(r.status_code, 200)
            self.assertEqual("Money in this month" in r.content.decode(), seen)
