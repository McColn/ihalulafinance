from datetime import date, timedelta
from decimal import Decimal as D
from io import BytesIO, StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import Role
from accounts.permissions import catalog_permissions
from assets.models import Asset, AssetCategory
from employees.models import Employee
from finance.models import Expense, Income
from payments.models import PaymentRequest

from . import ledger, statements
from .models import Account, JournalEntry


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


def acc(key):
    return Account.objects.get(key=key)


class BooksTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.y = self.today.year
        self.accountant = Employee.objects.create_user("a@corp.test", "x", first_name="Asha", last_name="Acc")
        self.accountant.groups.add(make_role("Books", "accounting.view_financial_reports", "accounting.manage_books",
                                             "accounting.view_company_report"))
        self.viewer = Employee.objects.create_user("v@corp.test", "x", first_name="Vera", last_name="View")
        self.viewer.groups.add(make_role("Viewer", "accounting.view_financial_reports"))
        self.staff = Employee.objects.create_user("s@corp.test", "x", first_name="Sam", last_name="Staff")
        self.client.force_login(self.accountant)

    def record(self):
        """A small year of records across every source."""
        jan = date(self.y, 1, 15)
        Income.objects.create(date=jan, category="sales", title="Sales", received_from="Client", amount=D("5000000"),
                              method="bank")
        Income.objects.create(date=jan, category="capital", title="Capital", received_from="Owner",
                              amount=D("2000000"), method="cash")
        Income.objects.create(date=jan, category="loan", title="Loan", received_from="Bank", amount=D("3000000"),
                              method="bank")
        Expense.objects.create(date=jan, category="utilities", title="Power", amount=D("400000"))
        Expense.objects.create(date=jan, category="paye", source="employee", title="PAYE", amount=D("300000"))
        req = PaymentRequest.objects.create(title="Fuel", category="travel", amount=D("150000"), purpose="Trip",
                                            requested_by=self.staff, status="paid", payment_method="mobile")
        Expense.objects.create(date=jan, category="travel", source="request", title="Fuel", amount=D("150000"),
                               payment_request=req)
        cat = AssetCategory.objects.create(name="IT", code="IT", useful_life_years=3)
        Asset.objects.create(tag="IT-0001", name="Laptop", category=cat, purchase_cost=D("3000000"),
                             purchase_date=date(self.y - 2, 1, 1), depreciation="straight", useful_life_years=3)
        return req

    # ------------------------------------------------------------ the core promise
    def test_every_transaction_and_statement_balances(self):
        self.record()
        txns = ledger.transactions(self.today)
        self.assertTrue(txns)
        self.assertTrue(all(t.balanced for t in txns))
        for day in (date(self.y - 1, 12, 31), date(self.y, 1, 1), date(self.y, 1, 31), self.today):
            tb = statements.trial_balance(day)
            self.assertTrue(tb["balanced"], day)
            bs = statements.balance_sheet(day)
            self.assertTrue(bs["balanced"], day)
            self.assertEqual(bs["total_assets"], bs["total_liabilities"] + bs["total_equity"])

    def test_records_land_in_the_right_accounts(self):
        self.record()
        bal = statements.account_balances(self.today)
        self.assertEqual(bal[acc("sales").pk], D("5000000"))
        self.assertEqual(bal[acc("capital").pk], D("2000000"))
        self.assertEqual(bal[acc("loans").pk], D("3000000"))
        self.assertEqual(bal[acc("cash").pk], D("2000000"))
        self.assertEqual(bal[acc("bank").pk], D("5000000") + D("3000000") - D("400000") - D("300000"))
        self.assertEqual(bal[acc("mobile").pk], D("-150000"))  # paid from mobile money
        self.assertEqual(bal[acc("taxes").pk], D("300000"))
        self.assertEqual(bal[acc("ppe").pk], D("3000000"))
        self.assertEqual(bal[acc("opening_equity").pk], D("3000000"))  # asset entered without a payment
        pl = statements.income_statement(date(self.y, 1, 1), self.today)
        self.assertEqual(pl["total_income"], D("5000000"))  # loan and capital are not income

    def test_depreciation_and_earlier_years_go_to_retained_earnings(self):
        self.record()
        bs = statements.balance_sheet(self.today)
        dep_total = -next(r["amount"] for s in bs["assets"] for r in s["rows"] if r["account"].key == "acc_dep")
        self.assertGreater(dep_total, D("1900000"))  # two years and more of a three-year life
        tb = statements.trial_balance(self.today)
        retained = next(r for g in tb["groups"] for r in g["rows"] if r["account"].key == "retained")
        self.assertGreater(retained["debit"], 0)  # earlier years' depreciation was a loss
        this_year = statements.income_statement(date(self.y, 1, 1), self.today)
        dep = next(s["total"] for s in this_year["expenses"] if s["key"] == "depreciation")
        self.assertLess(dep, D("1000001"))  # only this year's share

    def test_bought_asset_is_not_an_expense_and_disposal_gain(self):
        cat = AssetCategory.objects.create(name="Vehicles", code="VEH", useful_life_years=5)
        day = date(self.y, 2, 1)
        expense = Expense.objects.create(date=day, category="equipment", title="Car", amount=D("10000000"))
        asset = Asset.objects.create(tag="VEH-0001", name="Car", category=cat, purchase_cost=D("10000000"),
                                     purchase_date=day, purchase_expense=expense, depreciation="none")
        pl = statements.income_statement(date(self.y, 1, 1), self.today)
        self.assertEqual(pl["total_expenses"], 0)
        sale = Income.objects.create(date=day + timedelta(days=10), category="asset_sale", title="Car sold",
                                     received_from="Buyer", amount=D("11000000"), method="bank")
        asset.status, asset.disposed_on, asset.disposal_method = "disposed", day + timedelta(days=10), "sold"
        asset.disposal_amount, asset.disposal_income = D("11000000"), sale
        asset.save()
        bal = statements.account_balances(self.today)
        self.assertEqual(bal[acc("disposals").pk], D("1000000"))  # gain
        self.assertEqual(bal.get(acc("ppe").pk, 0), 0)
        self.assertTrue(statements.balance_sheet(self.today)["balanced"])

    # ------------------------------------------------------------ journal entries
    def test_journal_must_balance_then_reverse_and_delete(self):
        url = reverse("journal_new")
        bank, loans = acc("bank"), acc("loans")
        base = {"date": self.today, "kind": "general", "description": "Loan repayment", "reference": "R1",
                "lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000", "lines-0-account": loans.pk, "lines-0-debit": "1,000,000",
                "lines-1-account": bank.pk, "lines-1-credit": "900,000"}
        r = self.client.post(url, base)
        self.assertContains(r, "must be equal")
        self.assertFalse(JournalEntry.objects.exists())
        base["lines-1-credit"] = "1,000,000"
        r = self.client.post(url, base)
        entry = JournalEntry.objects.get()
        self.assertRedirects(r, entry.get_absolute_url())
        self.assertEqual(entry.total, D("1000000"))
        self.assertEqual(statements.account_balances(self.today)[loans.pk], D("-1000000"))

        self.client.post(reverse("journal_reverse", args=[entry.pk]))
        self.assertEqual(JournalEntry.objects.count(), 2)
        self.assertEqual(statements.account_balances(self.today).get(loans.pk, 0), 0)
        self.client.post(reverse("journal_delete", args=[entry.pk]))
        self.assertEqual(JournalEntry.objects.count(), 1)
        self.assertTrue(statements.trial_balance(self.today)["balanced"])

    def test_opening_balances_balance_through_opening_equity(self):
        url = reverse("opening_balances")
        bank, loans = acc("bank"), acc("loans")
        day = date(self.y - 1, 12, 31)
        self.client.post(url, {"date": day, f"dr_{bank.pk}": "800,000", f"cr_{loans.pk}": "300,000"})
        entry = JournalEntry.objects.get(kind="opening")
        self.assertEqual(entry.lines.count(), 3)
        bal = statements.account_balances(self.today)
        self.assertEqual(bal[acc("opening_equity").pk], D("500000"))
        self.client.post(url, {"date": day, f"dr_{bank.pk}": "1,000,000"})  # saving again replaces it
        self.assertEqual(JournalEntry.objects.filter(kind="opening").count(), 1)
        self.assertEqual(statements.account_balances(self.today)[bank.pk], D("1000000"))
        self.assertTrue(statements.balance_sheet(self.today)["balanced"])

    def test_accounts_rules(self):
        r = self.client.post(reverse("account_list"), {"code": "6000", "name": "Rent", "type": "expense",
                                                       "section": "current_asset", "is_active": "on"})
        self.assertContains(r, "Choose a section of expense accounts")
        self.client.post(reverse("account_list"), {"code": "5180", "name": "Rent", "type": "expense",
                                                   "section": "operating_expense", "is_active": "on"})
        rent = Account.objects.get(code="5180")
        self.client.post(reverse("account_delete", args=[acc("bank").pk]))
        self.assertTrue(Account.objects.filter(key="bank").exists())
        self.client.post(reverse("account_delete", args=[rent.pk]))
        self.assertFalse(Account.objects.filter(code="5180").exists())

    # ------------------------------------------------------------ pages
    def test_pages_exports_and_permissions(self):
        self.record()
        names = ["company_report", "balance_sheet", "income_statement", "trial_balance", "account_list",
                 "journal_list"]
        for n in names:
            self.assertEqual(self.client.get(reverse(n)).status_code, 200, n)
        self.assertContains(self.client.get(reverse("trial_balance")), "Balanced")
        self.assertContains(self.client.get(reverse("balance_sheet")), "Balanced")
        self.assertEqual(self.client.get(reverse("account_ledger", args=[acc("bank").pk])).status_code, 200)
        for q in ("?period=last_year", "?period=this_month", "?period=custom&from=2020-01-01&to=2020-03-31",
                  "?period=custom&from=bad"):
            self.assertEqual(self.client.get(reverse("company_report") + q).status_code, 200, q)
        r = self.client.get(reverse("trial_balance") + "?export=xlsx")
        ws = load_workbook(BytesIO(r.content)).active
        totals = [row for row in ws.iter_rows(values_only=True) if row[1] == "Total"][0]
        self.assertEqual(totals[2], totals[3])
        for n in ("balance_sheet", "income_statement", "company_report"):
            r = self.client.get(reverse(n) + "?export=xlsx")
            self.assertTrue(r["Content-Type"].startswith("application/vnd.openxmlformats"), n)

        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse("balance_sheet")).status_code, 200)
        self.assertEqual(self.client.get(reverse("journal_new")).status_code, 403)
        self.assertEqual(self.client.get(reverse("company_report")).status_code, 403)
        self.client.force_login(self.staff)
        for n in names:
            self.assertEqual(self.client.get(reverse(n)).status_code, 403, n)

    def test_seed_books(self):
        self.record()
        call_command("seed_books", stdout=StringIO())
        self.assertTrue(JournalEntry.objects.filter(kind="opening").exists())
        self.assertTrue(statements.balance_sheet(self.today)["balanced"])
        self.assertTrue(statements.trial_balance(self.today)["balanced"])
