from datetime import date, timedelta
from decimal import Decimal as D
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.navigation import build_menu
from employees.models import Employee

from .models import Expense, Income


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


class CashFlowTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.client.force_login(self.admin)
        Expense.objects.create(date=date(2026, 11, 28), category="salaries", source="net_pay",
                               title="Net salaries — November", payee="Employees", amount=D("4000000"))
        Expense.objects.create(date=date(2026, 10, 5), category="supplies", source="request",
                               title="Printer toner", payee="Office Mart", amount=D("250000"))
        Income.objects.create(date=date(2026, 11, 10), category="contract", title="Website project",
                              received_from="Kilimo Bora", amount=D("9000000"), method="bank", reference="FT1")
        Income.objects.create(date=date(2026, 10, 2), category="sales", title="Furniture sale",
                              received_from="Upendo Traders", amount=D("600000"), method="cash")

    def test_all_shows_both_ways_and_the_net(self):
        r = self.client.get(reverse("cash_flow"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual([row["flow"] for row in r.context["rows"]], ["out", "in", "out", "in"])  # newest first
        self.assertEqual((r.context["total_in"], r.context["total_out"]), (D("9600000"), D("4250000")))
        net = next(s for s in r.context["stats"] if s["label"] == "Net cash flow")
        self.assertEqual(net["value"], D("5350000"))

    def test_filters(self):
        get = lambda name="cash_flow", **q: self.client.get(reverse(name), q).context
        self.assertEqual([r["title"] for r in get("income_list")["rows"]], ["Website project", "Furniture sale"])
        self.assertEqual(len(get("expense_list")["rows"]), 2)
        self.assertEqual([r["title"] for r in get(month="10")["rows"]], ["Printer toner", "Furniture sale"])
        self.assertEqual([r["title"] for r in get(q="kilimo")["rows"]], ["Website project"])
        # A filter that fits only one side shows that side.
        self.assertEqual(get(category="sales")["f"]["flow"], "in")
        self.assertEqual([r["title"] for r in get(source="request")["rows"]], ["Printer toner"])
        self.assertEqual([r["title"] for r in get("income_list", method="cash")["rows"]], ["Furniture sale"])
        # The old Expenses page still filters as before.
        self.assertEqual([e.category for e in get("expense_list", category="salaries")["expenses"]], ["salaries"])

    def test_excel_download_follows_the_filters(self):
        r = self.client.get(reverse("cash_flow_export"), {"year": "2026", "month": "11"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment;", r["Content-Disposition"])
        wb = load_workbook(BytesIO(r.content))
        ws = wb["Cash flow"]
        header = [c.value for c in ws[4]]
        self.assertEqual(header[-2:], ["Money in", "Money out"])
        body = [[c.value for c in row] for row in ws.iter_rows(min_row=5, max_row=6)]
        self.assertEqual([(b[1], b[3]) for b in body], [("Out", "Net salaries — November"), ("In", "Website project")])
        self.assertEqual((body[0][-1], body[1][-2]), (4000000, 9000000))
        self.assertIn("November", ws["A2"].value)
        months = [[c.value for c in row] for row in wb["By month"].iter_rows(min_row=5, max_row=5)]
        self.assertEqual(months[0][:4], ["November 2026", 9000000, 4000000, 5000000])
        only_in = load_workbook(BytesIO(self.client.get(reverse("cash_flow_export"), {"flow": "in"}).content))
        self.assertEqual([c.value for c in only_in["Cash flow"][4]][-1], "Money in")
        self.assertEqual(only_in["Cash flow"].cell(row=6, column=4).value, "Furniture sale")

    def test_record_edit_and_delete_money_in(self):
        today = timezone.localdate()
        data = {"date": today.isoformat(), "category": "fees", "title": "Consultancy fees",
                "received_from": "Tanga Water", "amount": "1,500,000", "method": "mobile",
                "account": "M-Pesa till 556677", "reference": "QK83HD", "notes": ""}
        r = self.client.post(reverse("income_add"), data)
        self.assertRedirects(r, reverse("income_list"))
        income = Income.objects.get(title="Consultancy fees")
        self.assertEqual((income.amount, income.created_by), (D("1500000"), self.admin))
        self.assertContains(self.client.get(reverse("cash_flow")), "Consultancy fees")
        r = self.client.post(reverse("income_add"), dict(data, another="1", title="Second"))
        self.assertRedirects(r, reverse("income_add"))

        r = self.client.post(reverse("income_add"), dict(data, amount="0",
                                                         date=(today + timedelta(days=1)).isoformat()))
        self.assertContains(r, "Enter an amount above zero.")
        self.assertContains(r, "cannot be dated in the future")

        self.client.post(reverse("income_edit", args=[income.pk]), dict(data, amount="1600000"))
        income.refresh_from_db()
        self.assertEqual(income.amount, D("1600000"))
        self.client.post(reverse("income_delete", args=[income.pk]))
        self.assertFalse(Income.objects.filter(pk=income.pk).exists())

    def test_permissions_and_menu(self):
        def login(*keys):
            user = Employee.objects.create_user(f"u{Employee.objects.count()}@corp.test", "x",
                                                first_name="U", last_name="Ser")
            if keys:
                user.groups.add(make_role(f"r{Role.objects.count()}", *keys))
            self.client.force_login(user)
            request = self.client.get(reverse("profile")).wsgi_request
            return {c["label"] for g in build_menu(request) if g["key"] == "cashflow" for c in g["children"]}

        self.assertEqual(login(), set())
        for name in ("cash_flow", "income_list", "expense_list", "income_add", "cash_flow_export"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

        self.assertEqual(login("finance.view_expense"), {"Cash flow", "Expenses"})
        r = self.client.get(reverse("cash_flow"))
        self.assertEqual({row["flow"] for row in r.context["rows"]}, {"out"})  # cannot see money in
        self.assertNotContains(r, "Website project")
        self.assertEqual(self.client.get(reverse("income_list")).status_code, 403)
        wb = load_workbook(BytesIO(self.client.get(reverse("cash_flow_export"), {"flow": "in"}).content))
        self.assertNotIn("Money in", [c.value for c in wb["Cash flow"][4]])

        self.assertEqual(login("finance.view_income", "finance.add_income"), {"Cash flow", "Money in",
                                                                             "Record money in"})
        self.assertEqual(self.client.get(reverse("income_add")).status_code, 200)
        income = Income.objects.first()
        self.assertEqual(self.client.get(reverse("income_edit", args=[income.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("income_delete", args=[income.pk])).status_code, 403)
