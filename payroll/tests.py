from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from accounts.permissions import catalog_permissions
from employees.models import Employee, OtherDeduction
from finance.models import Expense

from .models import Payroll, PayrollEntry

D = Decimal


def release_all(payroll, accountant, director):
    """Send every payment of an approved payroll and release it with the SMS code, as the
    accountant and the director would."""
    import re as _re
    from django.test import override_settings as _override
    from core import sms
    from . import disbursement
    for payment in payroll.payments.all():
        payment.lines.filter(account_number="").update(method="bank", institution="NMB Bank", account_number="ACC-1")
        disbursement.initiate(payment, accountant)
    ids = list(payroll.payments.values_list("pk", flat=True))
    with _override(SMS_BACKEND="locmem"):
        token, _ = disbursement.request_token(director, ids)
        code = _re.match(r"(\d{6}) ", sms.outbox[-1]["text"]).group(1)
        disbursement.approve(director, token.pk, code, ids)


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


class PayrollTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        # 1,000,000 gross, NSSF + PAYE + NHIF: take-home 774,500 (see employees.tests).
        self.wema = Employee.objects.create_user(
            "w@corp.test", "x", first_name="Wema", last_name="Kweka", gross_salary=D("1000000"),
            deduct_nssf=True, deduct_paye=True, deduct_nhif=True, deduct_heslb=False)
        OtherDeduction.objects.create(employee=self.wema, name="SACCOS", kind="amount", value=D("20000"))
        # 500,000 gross, NSSF only: no NHIF employer share.
        self.juma = Employee.objects.create_user(
            "j@corp.test", "x", first_name="Juma", last_name="Ali", gross_salary=D("500000"),
            deduct_nssf=True, deduct_paye=False, deduct_nhif=False)
        OtherDeduction.objects.create(employee=self.juma, name="saccos ", kind="amount", value=D("5000"))
        Employee.objects.create_user("n@corp.test", "x", first_name="No", last_name="Salary")
        Employee.objects.create_user("i@corp.test", "x", first_name="In", last_name="Active",
                                     gross_salary=D("900000"), is_active=False)
        self.client.force_login(self.admin)

    def submit(self, ids, year=2026, month=6, approve=True):
        """Submit a payroll and, unless approve=False, give it final approval straight away."""
        r = self.client.post(reverse("payroll_new"), {"year": year, "month": month, "ids": ids})
        pending = Payroll.objects.filter(year=year, month=month, status="pending").first()
        if approve and pending:
            self.client.post(reverse("payroll_approve", args=[pending.pk]))
        return r

    def test_employer_contributions(self):
        b = self.wema.salary_breakdown()
        employer = {line.key: line.amount for line in b.employer_lines}
        self.assertEqual(employer, {"employer_nssf": D("100000.00"), "employer_nhif": D("30000.00"),
                                    "sdl": D("35000.00"), "wcf": D("5000.00")})
        self.assertEqual(b.cost, D("1170000.00"))
        self.assertNotIn("employer_nhif", {line.key for line in self.juma.salary_breakdown().employer_lines})

    def test_preview_lists_active_employees_with_salary(self):
        r = self.client.get(reverse("payroll_new"), {"year": 2026, "month": 6})
        self.assertEqual(r.status_code, 200)
        names = [row.full_name for row in r.context["rows"]]
        self.assertEqual(names, ["Juma Ali", "Wema Kweka"])
        self.assertEqual(r.context["missing_salary"], 2)  # the admin and "No Salary"
        self.assertEqual(r.context["totals"]["gross"], D("1500000.00"))
        self.assertContains(r, "Expenses when paid")

    def test_submit_then_approve_records_expenses(self):
        r = self.submit([self.wema.pk, self.juma.pk], approve=False)
        payroll = Payroll.objects.get(year=2026, month=6)
        self.assertRedirects(r, payroll.get_absolute_url())
        self.assertEqual(payroll.status, "pending")
        self.assertFalse(payroll.expenses.exists())  # nothing recorded before approval
        self.client.post(reverse("payroll_approve", args=[payroll.pk]))
        payroll.refresh_from_db()
        self.assertEqual(payroll.status, "approved")
        self.assertFalse(payroll.expenses.exists())  # recorded only when the payments are released
        release_all(payroll, self.admin, self.admin)
        self.assertEqual(payroll.employee_count, 2)
        self.assertEqual(payroll.pay_date.isoformat(), "2026-06-30")
        wema = payroll.entries.get(employee=self.wema)
        self.assertEqual((wema.gross, wema.paye, wema.total_deductions, wema.net),
                         (D("1000000"), D("95500"), D("245500"), D("754500")))
        self.assertEqual(wema.employer_total, D("170000"))

        expenses = {(e.category, e.source): e.amount for e in payroll.expenses.all()}
        self.assertEqual(expenses[("nssf", "employee")], D("150000"))   # 100,000 + 50,000
        self.assertEqual(expenses[("nssf", "employer")], D("150000"))
        self.assertEqual(expenses[("nhif", "employer")], D("30000"))
        self.assertEqual(expenses[("sdl", "employer")], D("52500"))     # 3.5% of 1,500,000
        self.assertEqual(expenses[("wcf", "employer")], D("7500"))
        self.assertEqual(expenses[("deduction", "employee")], D("25000"))  # "SACCOS" and "saccos " together
        self.assertNotIn(("heslb", "employee"), expenses)                # nothing to record
        total = sum(e.amount for e in payroll.expenses.all())
        self.assertEqual(total, payroll.total_cost)
        self.assertEqual(payroll.total_cost, payroll.total_gross + payroll.total_employer)

    def test_only_one_payroll_per_month(self):
        self.submit([self.wema.pk])
        r = self.submit([self.juma.pk])
        self.assertEqual(Payroll.objects.count(), 1)
        payroll = Payroll.objects.get()
        self.assertRedirects(r, payroll.get_absolute_url())  # the month is done: open it instead
        self.assertEqual(list(payroll.entries.values_list("full_name", flat=True)), ["Wema Kweka"])
        r = self.client.get(reverse("payroll_new"), {"year": 2026, "month": 6})
        self.assertRedirects(r, payroll.get_absolute_url())
        picker = self.client.get(reverse("payroll_new"), {"year": 2026})
        june = picker.context["months"][5]
        self.assertEqual(june["payroll"], payroll)

    def test_removed_employees_are_not_paid(self):
        self.submit([self.juma.pk])
        payroll = Payroll.objects.get()
        self.assertEqual(payroll.employee_count, 1)
        self.assertEqual(payroll.total_gross, D("500000"))

    def test_cannot_pay_inactive_or_unknown_or_nobody(self):
        inactive = Employee.objects.get(email="i@corp.test")
        r = self.submit([inactive.pk, 9999])
        self.assertEqual(Payroll.objects.count(), 0)
        self.assertRedirects(r, reverse("payroll_new") + "?year=2026&month=6")

    def test_negative_take_home_is_refused(self):
        OtherDeduction.objects.create(employee=self.juma, name="Loan", kind="amount", value=D("600000"))
        self.submit([self.juma.pk, self.wema.pk])
        self.assertEqual(Payroll.objects.count(), 0)

    def test_month_too_far_ahead_shows_the_picker(self):
        today = timezone.localdate()
        r = self.client.get(reverse("payroll_new"), {"year": today.year + 1, "month": 12})
        self.assertTemplateUsed(r, "payroll/payroll_pick.html")

    def test_payslips(self):
        self.submit([self.wema.pk, self.juma.pk])
        entry = PayrollEntry.objects.get(employee=self.wema)
        r = self.client.get(reverse("payslip_pdf", args=[entry.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertIn("payslip-EMP-", r["Content-Disposition"])
        r = self.client.get(reverse("payroll_payslips_pdf", args=[entry.payroll.pk]))
        self.assertTrue(r.content.startswith(b"%PDF"))

        # An employee downloads their own payslip, and sees it on their profile, but not someone else's.
        self.client.force_login(self.wema)
        self.assertEqual(self.client.get(reverse("payslip_pdf", args=[entry.pk])).status_code, 200)
        other = PayrollEntry.objects.get(employee=self.juma)
        self.assertEqual(self.client.get(reverse("payslip_pdf", args=[other.pk])).status_code, 403)
        profile = self.client.get(reverse("employee_detail", args=[self.wema.pk]))
        self.assertContains(profile, reverse("payslip_pdf", args=[entry.pk]))
        self.assertEqual(self.client.get(reverse("payroll_list")).status_code, 403)

    def test_entry_keeps_details_after_employee_changes(self):
        self.submit([self.wema.pk])
        self.wema.gross_salary = D("2000000")
        self.wema.last_name = "Changed"
        self.wema.save()
        entry = PayrollEntry.objects.get()
        self.assertEqual((entry.full_name, entry.gross), ("Wema Kweka", D("1000000")))

    def test_delete_removes_entries_and_expenses(self):
        self.submit([self.wema.pk])
        payroll = Payroll.objects.get()
        r = self.client.post(reverse("payroll_delete", args=[payroll.pk]))
        self.assertRedirects(r, reverse("payroll_list"))
        self.assertFalse(PayrollEntry.objects.exists())
        self.assertFalse(Expense.objects.exists())

    def test_pages_render(self):
        self.submit([self.wema.pk, self.juma.pk])
        payroll = Payroll.objects.get()
        release_all(payroll, self.admin, self.admin)
        for url in (reverse("payroll_list"), reverse("payroll_new"), payroll.get_absolute_url(),
                    reverse("expense_list"), reverse("expense_list") + "?category=nssf&source=employer"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        r = self.client.get(reverse("expense_list"), {"category": "sdl"})
        self.assertEqual([e.category for e in r.context["expenses"]], ["sdl"])
        self.assertContains(self.client.get(reverse("payroll_list")), "June 2026")

    def test_permissions(self):
        clerk = Employee.objects.create_user("c@corp.test", "x", first_name="Cleo", last_name="Clerk")
        clerk.groups.add(make_role("Payroll viewer", "payroll.view_payroll"))
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(reverse("payroll_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("payroll_new")).status_code, 403)
        self.assertEqual(self.client.get(reverse("expense_list")).status_code, 403)
        self.assertEqual(self.submit([self.wema.pk]).status_code, 403)
        menu = self.client.get(reverse("payroll_list")).context["nav_menu"]
        payroll_menu = next(g for g in menu if g["key"] == "payroll")
        self.assertEqual((payroll_menu["link"], payroll_menu["url"], payroll_menu["children"]),
                         (True, "payroll_list", []))  # one link, no submenu
        self.assertNotIn("expenses", [g["key"] for g in menu])  # no permission, no Expenses link
        # Someone who may only run payrolls is taken straight to the run page.
        runner = Employee.objects.create_user("r@corp.test", "x", first_name="Rex", last_name="Runner")
        runner.groups.add(make_role("Payroll runner", "payroll.add_payroll"))
        self.client.force_login(runner)
        menu = self.client.get(reverse("payroll_new")).context["nav_menu"]
        payroll_menu = next(g for g in menu if g["key"] == "payroll")
        self.assertEqual((payroll_menu["url"], payroll_menu["active"]), ("payroll_new", True))


class MyPayslipsTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.wema = Employee.objects.create_user("w@corp.test", "x", first_name="Wema", last_name="Kweka",
                                                 gross_salary=D("1000000"))
        self.juma = Employee.objects.create_user("j@corp.test", "x", first_name="Juma", last_name="Ali",
                                                 gross_salary=D("500000"))
        self.client.force_login(self.admin)
        for month in (9, 10, 11):
            self.client.post(reverse("payroll_new"), {"year": 2026, "month": month,
                                                      "ids": [self.wema.pk, self.juma.pk]})
            self.client.post(reverse("payroll_approve", args=[Payroll.objects.get(month=month).pk]))
        self.client.force_login(self.wema)

    def test_sign_in_lands_on_the_dashboard(self):
        self.assertRedirects(self.client.get(reverse("home")), reverse("dashboard"))
        r = self.client.get(reverse("my_payslips"))
        self.assertIn("My payslips", [c["label"] for g in r.context["nav_menu"] for c in g["children"]])

    def test_latest_payslip_by_default(self):
        r = self.client.get(reverse("my_payslips"))
        self.assertEqual(r.context["slip"].payroll.month, 11)
        self.assertTrue(r.context["is_latest"])
        self.assertEqual(r.context["older"].payroll.month, 10)
        self.assertIsNone(r.context["newer"])
        self.assertContains(r, "November 2026")
        self.assertContains(r, "774,500")  # take-home on 1,000,000 with NSSF, PAYE and NHIF

    def test_all_payslips_toggle(self):
        r = self.client.get(reverse("my_payslips"), {"show": "all"})
        self.assertEqual([e.payroll.month for e in r.context["years"][0]["slips"]], [11, 10, 9])
        self.assertEqual(r.context["ytd"]["count"], 3)
        self.assertEqual(r.context["ytd"]["net"], D("774500") * 3)

    def test_earlier_payslip_and_privacy(self):
        september = PayrollEntry.objects.get(employee=self.wema, payroll__month=9)
        r = self.client.get(reverse("my_payslips"), {"slip": september.pk})
        self.assertEqual(r.context["slip"], september)
        self.assertFalse(r.context["is_latest"])
        theirs = PayrollEntry.objects.get(employee=self.juma, payroll__month=9)
        self.assertEqual(self.client.get(reverse("my_payslips"), {"slip": theirs.pk}).status_code, 404)
        view = self.client.get(reverse("payslip_pdf", args=[september.pk]), {"view": "1"})
        self.assertTrue(view["Content-Disposition"].startswith("inline"))

    def test_no_payslips_yet(self):
        self.client.force_login(Employee.objects.create_user("n@corp.test", "x", first_name="New", last_name="Hire"))
        self.assertContains(self.client.get(reverse("my_payslips")), "No payslips yet")



class ApprovalTests(TestCase):
    def setUp(self):
        self.clerk = Employee.objects.create_user("clerk@corp.test", "x", first_name="Cleo", last_name="Clerk")
        self.clerk.groups.add(make_role("Payroll officer", "payroll.view_payroll", "payroll.add_payroll"))
        self.director = Employee.objects.create_user("dir@corp.test", "x", first_name="Dina", last_name="Director")
        self.director.groups.add(make_role("Director", "payroll.view_payroll", "payroll.approve_payroll",
                                           "finance.view_expense"))
        self.wema = Employee.objects.create_user("w@corp.test", "x", first_name="Wema", last_name="Kweka",
                                                 gross_salary=D("1000000"))
        self.client.force_login(self.clerk)
        self.client.post(reverse("payroll_new"), {"year": 2026, "month": 6, "ids": [self.wema.pk]})
        self.payroll = Payroll.objects.get()

    def test_submitted_payroll_waits_for_approval(self):
        self.assertEqual(self.payroll.status, "pending")
        self.assertFalse(Expense.objects.exists())
        self.assertEqual(list(self.payroll.actions.values_list("kind", "by")), [("submitted", self.clerk.pk)])
        # The employee cannot see the payslip yet.
        self.client.force_login(self.wema)
        self.assertContains(self.client.get(reverse("my_payslips")), "No payslips yet")
        entry = self.payroll.entries.get()
        self.assertEqual(self.client.get(reverse("payslip_pdf", args=[entry.pk])).status_code, 404)
        # The month is taken while the payroll is pending.
        self.client.force_login(self.clerk)
        r = self.client.get(reverse("payroll_new"), {"year": 2026, "month": 6})
        self.assertRedirects(r, self.payroll.get_absolute_url())

    def test_only_approvers_decide(self):
        self.assertEqual(self.client.get(reverse("approvals")).status_code, 403)
        self.assertEqual(self.client.post(reverse("payroll_approve", args=[self.payroll.pk])).status_code, 403)
        self.payroll.refresh_from_db()
        self.assertEqual(self.payroll.status, "pending")

    def test_submitter_cannot_approve_own_payroll(self):
        self.clerk.groups.add(make_role("Officer who approves", "payroll.approve_payroll"))
        self.client.post(reverse("payroll_approve", args=[self.payroll.pk]))
        self.payroll.refresh_from_db()
        self.assertEqual(self.payroll.status, "pending")

    def test_director_approves(self):
        self.client.force_login(self.director)
        self.assertRedirects(self.client.get(reverse("payroll_approvals")), reverse("approvals") + "?kind=payroll")
        page = self.client.get(reverse("approvals"))
        self.assertEqual(page.context["pending"], [self.payroll])
        self.assertEqual([k["key"] for k in page.context["kinds"]], ["payroll"])  # only what they decide
        group = next(g for g in page.context["nav_menu"] if g["key"] == "approvals")
        self.assertEqual((group["link"], group["children"], group["badge"], group["active"]), (True, [], 1, True))

        r = self.client.post(reverse("payroll_approve", args=[self.payroll.pk]),
                             {"note": "OK to pay", "next": reverse("approvals")})
        self.assertRedirects(r, reverse("approvals"))
        self.payroll.refresh_from_db()
        self.assertEqual((self.payroll.status, self.payroll.decided_by, self.payroll.decision_note),
                         ("approved", self.director, "OK to pay"))
        self.assertFalse(Expense.objects.exists())  # each payment records its expenses when released
        self.assertEqual(self.payroll.payments.count(), 1 + 3 + 2)  # net, PAYE, NSSF, NHIF, SDL, WCF
        # Approving again changes nothing.
        count = Expense.objects.count()
        self.client.post(reverse("payroll_approve", args=[self.payroll.pk]))
        self.assertEqual(Expense.objects.count(), count)
        approved = self.client.get(reverse("approvals"), {"tab": "approved"}).context["approved"]
        self.assertEqual([(r["kind"], r["note"]) for r in approved], [("payroll", "OK to pay")])
        # Now the employee sees it.
        self.client.force_login(self.wema)
        self.assertEqual(self.client.get(reverse("my_payslips")).context["slip"].payroll, self.payroll)

    def test_cancel_needs_a_reason_and_frees_the_month(self):
        self.client.force_login(self.director)
        self.client.post(reverse("payroll_cancel", args=[self.payroll.pk]), {"note": "  "})
        self.payroll.refresh_from_db()
        self.assertEqual(self.payroll.status, "pending")
        self.client.post(reverse("payroll_cancel", args=[self.payroll.pk]), {"note": "Overtime missing"})
        self.payroll.refresh_from_db()
        self.assertEqual((self.payroll.status, self.payroll.decision_note), ("cancelled", "Overtime missing"))
        self.assertFalse(Expense.objects.exists())
        self.assertEqual(self.client.post(reverse("payroll_approve", args=[self.payroll.pk])).status_code, 302)
        self.payroll.refresh_from_db()
        self.assertEqual(self.payroll.status, "cancelled")  # a cancelled payroll cannot be approved

        # The month can be run again; the cancelled one stays in the history.
        self.client.force_login(self.clerk)
        self.client.post(reverse("payroll_new"), {"year": 2026, "month": 6, "ids": [self.wema.pk]})
        self.assertEqual(sorted(Payroll.objects.values_list("status", flat=True)), ["cancelled", "pending"])
        listing = self.client.get(reverse("payroll_list"), {"status": "cancelled"})
        self.assertEqual(listing.context["payrolls"], [self.payroll])


import re
from datetime import timedelta

from django.test import override_settings

from core import sms
from core.models import ApprovalToken, Notification

from .models import PaymentLine, PayrollPayment


def line_data(payment, changes=None):
    """POST data for the payment page's formset, with the lines as saved plus `changes`
    ({line pk: {field: value}})."""
    changes = changes or {}
    lines = list(payment.lines.all())
    data = {"lines-TOTAL_FORMS": str(len(lines)), "lines-INITIAL_FORMS": str(len(lines)),
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000"}
    for i, line in enumerate(lines):
        values = {"id": line.pk, "method": line.method, "institution": line.institution,
                  "account_name": line.account_name, "account_number": line.account_number,
                  "reference": line.reference}
        values.update(changes.get(line.pk, {}))
        data.update({f"lines-{i}-{k}": v for k, v in values.items()})
    return data


@override_settings(SMS_BACKEND="locmem")
class DisbursementTests(TestCase):
    """Approved payroll -> one payment per receiver -> accountant confirms accounts and pays ->
    director releases with an SMS code."""

    def setUp(self):
        sms.outbox.clear()
        self.clerk = Employee.objects.create_user("clerk@corp.test", "x", first_name="Cleo", last_name="Clerk")
        self.clerk.groups.add(make_role("Payroll officer", "payroll.view_payroll", "payroll.add_payroll"))
        self.director = Employee.objects.create_user("dir@corp.test", "x", first_name="Dina", last_name="Director",
                                                     phone="0712000111")
        # Roles with payroll approval also release payments (as the migration grants).
        self.director.groups.add(make_role("Director", "payroll.view_payroll", "payroll.approve_payroll",
                                           "payroll.disburse_payroll"))
        self.accountant = Employee.objects.create_user("acc@corp.test", "x", first_name="Amani", last_name="Accounts")
        self.accountant.groups.add(make_role("Accountant", "payments.process_payment"))

        self.wema = Employee.objects.create_user(  # bank account on her profile
            "w@corp.test", "x", first_name="Wema", last_name="Kweka", gross_salary=D("1000000"),
            bank_name="CRDB Bank", bank_account_number="0152 0000 1111", bank_account_name="WEMA KWEKA",
            mobile_money_network="M-Pesa", mobile_money_number="+255754000222")
        OtherDeduction.objects.create(employee=self.wema, name="SACCOS", kind="amount", value=D("20000"))
        self.juma = Employee.objects.create_user(  # mobile money only
            "j@corp.test", "x", first_name="Juma", last_name="Ali", gross_salary=D("500000"),
            deduct_paye=False, deduct_nhif=False, mobile_money_network="Airtel Money",
            mobile_money_number="+255784000333")
        self.neema = Employee.objects.create_user(  # no account recorded
            "n@corp.test", "x", first_name="Neema", last_name="Nyoni", gross_salary=D("400000"),
            deduct_paye=False, deduct_nhif=False)

        self.client.force_login(self.clerk)
        self.client.post(reverse("payroll_new"), {"year": 2026, "month": 6,
                                                  "ids": [self.wema.pk, self.juma.pk, self.neema.pk]})
        self.payroll = Payroll.objects.get()
        self.client.force_login(self.director)
        self.client.post(reverse("payroll_approve", args=[self.payroll.pk]))
        self.payroll.refresh_from_db()

    def payment(self, key):
        return PayrollPayment.objects.get(payroll=self.payroll, key=key)

    def fill_institutions(self):
        """Give every statutory / deduction payment an account, as the accountant would."""
        for p in self.payroll.payments.exclude(key="net"):
            p.lines.update(method="bank", institution="NMB Bank", account_number=f"ACC-{p.key}")

    def code(self):
        return re.match(r"(\d{6}) ", sms.outbox[-1]["text"]).group(1)

    def initiate(self, payment, user=None):
        self.client.force_login(user or self.accountant)
        return self.client.post(payment.get_absolute_url(), {**line_data(payment), "action": "pay"})

    # ------------------------------------------------------------------ splitting
    def test_approval_splits_the_payroll_into_payments(self):
        amounts = {p.key: p.amount for p in self.payroll.payments.all()}
        self.assertEqual(list(amounts), ["net", "paye", "nssf", "nhif", "sdl", "wcf", "other:saccos"])
        self.assertEqual(amounts["net"], self.payroll.total_net)
        entries = list(self.payroll.entries.all())
        nssf = sum(e.nssf + e.employer_nssf for e in entries)
        self.assertEqual(amounts["nssf"], nssf)  # employee and employer shares go to NSSF together
        self.assertEqual([b["label"] for b in self.payment("nssf").breakdown], ["Employee share", "Employer share"])
        self.assertEqual(amounts["other:saccos"], D("20000"))
        self.assertEqual(sum(amounts.values()), self.payroll.total_cost)  # nothing lost, nothing counted twice
        self.assertTrue(all(p.status == "waiting" for p in self.payroll.payments.all()))
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains="ready for payment").exists())

    def test_net_lines_default_to_bank_then_mobile_money(self):
        lines = {l.name: l for l in self.payment("net").lines.all()}
        self.assertEqual(sum(l.amount for l in lines.values()), self.payroll.total_net)
        wema, juma, neema = lines["Wema Kweka"], lines["Juma Ali"], lines["Neema Nyoni"]
        self.assertEqual((wema.method, wema.institution, wema.account_number, wema.account_name),
                         ("bank", "CRDB Bank", "0152 0000 1111", "WEMA KWEKA"))
        self.assertEqual((juma.method, juma.institution, juma.account_number), ("mobile", "Airtel Money", "+255784000333"))
        self.assertEqual((neema.method, neema.account_number, neema.is_complete), ("", "", False))

    # ------------------------------------------------------------------ accountant
    def test_accountant_confirms_accounts_then_pays(self):
        net = self.payment("net")
        neema = net.lines.get(name="Neema Nyoni")
        wema = net.lines.get(name="Wema Kweka")
        # Pay is refused while someone has no account.
        r = self.initiate(net)
        net.refresh_from_db()
        self.assertEqual(net.status, "waiting")
        # Neema gets M-Pesa (number typed locally), Wema switches to her mobile money this month.
        self.client.post(net.get_absolute_url(), {**line_data(net, {
            neema.pk: {"method": "mobile", "institution": "M-Pesa", "account_number": "0765 444 555"},
            wema.pk: {"method": "mobile", "institution": "M-Pesa", "account_number": "0754000222"},
        }), "action": "save"})
        neema.refresh_from_db(); wema.refresh_from_db()
        self.assertEqual((neema.account_number, neema.edited), ("+255765444555", True))
        self.assertEqual((wema.method, wema.edited), ("mobile", True))
        self.wema.refresh_from_db()
        self.assertEqual(self.wema.bank_account_number, "0152 0000 1111")  # the profile is not changed

        r = self.initiate(net)
        self.assertRedirects(r, reverse("payment_queue") + "?tab=payroll")
        net.refresh_from_db()
        self.assertEqual((net.status, net.initiated_by), ("pending", self.accountant))
        self.assertTrue(Notification.objects.filter(recipient=self.director, text__contains="for final approval").exists())
        # Locked once sent: no more changes.
        self.client.post(net.get_absolute_url(), {**line_data(net, {neema.pk: {"account_number": "0700000000"}}),
                                                  "action": "save"})
        neema.refresh_from_db()
        self.assertEqual(neema.account_number, "+255765444555")

    def test_invalid_mobile_number_and_missing_method(self):
        net = self.payment("net")
        neema = net.lines.get(name="Neema Nyoni")
        r = self.client_as(self.accountant).post(net.get_absolute_url(), {**line_data(net, {
            neema.pk: {"method": "mobile", "institution": "M-Pesa", "account_number": "12"}}), "action": "save"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "valid mobile number")
        r = self.client.post(net.get_absolute_url(), {**line_data(net, {
            neema.pk: {"method": "", "account_number": "123456"}}), "action": "save"})
        self.assertContains(r, "Choose bank or mobile money")

    def test_forged_extra_line_is_ignored(self):
        net = self.payment("net")
        data = line_data(net)
        n = net.lines.count()
        data.update({"lines-TOTAL_FORMS": str(n + 1), f"lines-{n}-method": "bank", f"lines-{n}-institution": "X",
                     f"lines-{n}-account_number": "999", f"lines-{n}-account_name": "Thief", "action": "save"})
        self.client_as(self.accountant).post(net.get_absolute_url(), data)
        self.assertEqual(net.lines.count(), n)
        self.assertFalse(PaymentLine.objects.filter(account_name="Thief").exists())

    def test_reset_restores_profile_accounts(self):
        net = self.payment("net")
        wema = net.lines.get(name="Wema Kweka")
        self.client_as(self.accountant).post(net.get_absolute_url(), {
            **line_data(net, {wema.pk: {"account_number": "777"}}), "action": "save"})
        self.client.post(net.get_absolute_url(), {"action": "reset"})
        line = net.lines.get(name="Wema Kweka")
        self.assertEqual((line.account_number, line.edited), ("0152 0000 1111", False))

    def test_only_payment_officers_change_accounts(self):
        net = self.payment("net")
        wema = net.lines.get(name="Wema Kweka")
        self.client_as(self.clerk).post(net.get_absolute_url(), {
            **line_data(net, {wema.pk: {"account_number": "777"}}), "action": "save"})
        wema.refresh_from_db()
        self.assertEqual(wema.account_number, "0152 0000 1111")
        nobody = Employee.objects.create_user("x@corp.test", "x", first_name="No", last_name="Body")
        self.assertEqual(self.client_as(nobody).get(net.get_absolute_url()).status_code, 403)

    def client_as(self, user):
        self.client.force_login(user)
        return self.client

    # ------------------------------------------------------------------ final approval
    def send_all(self):
        self.fill_institutions()
        net = self.payment("net")
        neema = net.lines.get(name="Neema Nyoni")
        neema.method, neema.institution, neema.account_number = "mobile", "M-Pesa", "+255765444555"
        neema.save()
        for p in self.payroll.payments.all():
            self.initiate(p)
        return list(self.payroll.payments.all())

    def test_director_releases_with_sms_code(self):
        payments = self.send_all()
        self.assertTrue(all(p.status == "pending" for p in payments))
        ids = [p.pk for p in payments]
        self.client.force_login(self.director)
        page = self.client.get(reverse("approvals"))
        self.assertEqual(len(page.context["pending_payments"]), len(payments))
        menu = next(g for g in page.context["nav_menu"] if g["key"] == "approvals")
        self.assertEqual((menu["link"], menu["badge"], menu["active"]), (True, len(payments), True))

        r = self.client.post(reverse("payment_token"), {"ids": ids})
        token = ApprovalToken.objects.get(user=self.director)
        self.assertRedirects(r, reverse("payment_confirm", args=[token.pk]) + "?" + "&".join(f"ids={i}" for i in sorted(ids)))
        self.assertEqual(sms.outbox[-1]["to"], "+255712000111")
        self.assertNotIn(self.code(), token.code_hash)  # only a hash is stored
        confirm = reverse("payment_confirm", args=[token.pk])
        self.assertEqual(self.client.get(confirm, {"ids": ids}).status_code, 200)

        wrong = "000000" if self.code() != "000000" else "111111"
        self.client.post(confirm, {"ids": ids, "code": wrong})
        token.refresh_from_db()
        self.assertEqual(token.attempts, 1)
        self.assertEqual(self.payment("net").status, "pending")

        r = self.client.post(confirm, {"ids": ids, "code": self.code(), "note": "Payday"})
        self.assertRedirects(r, reverse("approvals") + "?tab=approved")
        approved_tab = self.client.get(reverse("approvals"), {"tab": "approved", "kind": "payment"})
        self.assertEqual(len(approved_tab.context["approved"]), len(payments))
        for p in self.payroll.payments.all():
            self.assertEqual((p.status, p.approved_by), ("paid", self.director))
        # Releasing recorded the expenses: together they are the payroll's total cost.
        self.assertEqual(sum(e.amount for e in self.payroll.expenses.all()), self.payroll.total_cost)
        # The employee hears where the money went; the code cannot be used again.
        self.assertTrue(Notification.objects.filter(recipient=self.wema, text__contains="CRDB Bank •••• 1111").exists())
        token.refresh_from_db()
        self.assertIsNotNone(token.used_at)
        # Paid money cannot be deleted with the payroll.
        self.client.post(reverse("payroll_delete", args=[self.payroll.pk]))
        self.assertTrue(Payroll.objects.filter(pk=self.payroll.pk).exists())

    def test_initiator_cannot_release_own_payment(self):
        self.accountant.groups.add(make_role("Accountant who approves", "payroll.disburse_payroll"))
        self.fill_institutions()
        paye = self.payment("paye")
        self.initiate(paye)
        r = self.client_as(self.accountant).post(reverse("payment_token"), {"ids": [paye.pk]})
        self.assertRedirects(r, reverse("approvals"))
        self.assertFalse(ApprovalToken.objects.exists())

    def test_code_is_tied_to_what_was_approved(self):
        self.fill_institutions()
        paye, sdl = self.payment("paye"), self.payment("sdl")
        self.initiate(paye); self.initiate(sdl)
        self.client.force_login(self.director)
        self.client.post(reverse("payment_token"), {"ids": [paye.pk]})
        token = ApprovalToken.objects.get()
        code = self.code()
        # The same code cannot release more than it was sent for.
        self.client.post(reverse("payment_confirm", args=[token.pk]), {"ids": [paye.pk, sdl.pk], "code": code})
        self.assertEqual(self.payment("sdl").status, "pending")
        # Returned and sent again: the old code no longer matches.
        self.client.post(reverse("payroll_payment_return", args=[paye.pk]), {"note": "Wrong control number"})
        self.assertEqual(self.payment("paye").status, "waiting")
        self.initiate(self.payment("paye"))
        self.client.force_login(self.director)
        self.client.post(reverse("payment_confirm", args=[token.pk]), {"ids": [paye.pk], "code": code})
        self.assertEqual(self.payment("paye").status, "pending")

    def test_expired_code_and_too_many_tries(self):
        self.fill_institutions()
        paye = self.payment("paye")
        self.initiate(paye)
        self.client.force_login(self.director)
        self.client.post(reverse("payment_token"), {"ids": [paye.pk]})
        token = ApprovalToken.objects.get()
        ApprovalToken.objects.filter(pk=token.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.client.post(reverse("payment_confirm", args=[token.pk]), {"ids": [paye.pk], "code": self.code()})
        self.assertEqual(self.payment("paye").status, "pending")

        self.client.post(reverse("payment_token"), {"ids": [paye.pk]})
        token = ApprovalToken.objects.filter(used_at__isnull=True).get()
        wrong = "000000" if self.code() != "000000" else "111111"
        for _ in range(5):
            self.client.post(reverse("payment_confirm", args=[token.pk]), {"ids": [paye.pk], "code": wrong})
        self.client.post(reverse("payment_confirm", args=[token.pk]), {"ids": [paye.pk], "code": self.code()})
        self.assertEqual(self.payment("paye").status, "pending")

    def test_someone_elses_code_does_not_work(self):
        other = Employee.objects.create_user("d2@corp.test", "x", first_name="Dan", last_name="Director")
        other.groups.add(make_role("Director 2", "payroll.disburse_payroll"))
        self.fill_institutions()
        paye = self.payment("paye")
        self.initiate(paye)
        self.client.force_login(self.director)
        self.client.post(reverse("payment_token"), {"ids": [paye.pk]})
        token = ApprovalToken.objects.get()
        r = self.client_as(other).post(reverse("payment_confirm", args=[token.pk]), {"ids": [paye.pk], "code": self.code()})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.payment("paye").status, "pending")

    def test_return_needs_a_reason(self):
        self.fill_institutions()
        paye = self.payment("paye")
        self.initiate(paye)
        self.client_as(self.director).post(reverse("payroll_payment_return", args=[paye.pk]), {"note": " "})
        self.assertEqual(self.payment("paye").status, "pending")
        r = self.client.post(reverse("payroll_payment_return", args=[paye.pk]), {"note": "Fix it"})
        self.assertRedirects(r, reverse("approvals") + "?tab=cancelled")
        self.assertEqual(self.payment("paye").status, "waiting")
        cancelled = self.client.get(reverse("approvals"), {"tab": "cancelled", "kind": "payment"}).context["cancelled"]
        self.assertEqual([(c["url"], c["note"]) for c in cancelled], [(paye.get_absolute_url(), "Fix it")])
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains="Fix it").exists())

    def test_institution_account_is_remembered_next_month(self):
        self.payment("paye").lines.update(institution="NMB Bank", account_number="TRA-001", account_name="TRA")
        self.client.force_login(self.clerk)
        self.client.post(reverse("payroll_new"), {"year": 2026, "month": 7, "ids": [self.wema.pk]})
        july = Payroll.objects.get(month=7)
        self.client_as(self.director).post(reverse("payroll_approve", args=[july.pk]))
        line = july.payments.get(key="paye").lines.get()
        self.assertEqual((line.institution, line.account_number), ("NMB Bank", "TRA-001"))

    def test_new_tab_says_what_is_still_with_the_accountant(self):
        page = self.client_as(self.director).get(reverse("approvals"))
        self.assertEqual(page.context["with_accountant"], self.payroll.payments.count())
        self.assertContains(page, "still with the accountant")

    def test_only_approvers_open_approvals(self):
        self.assertEqual(self.client_as(self.clerk).get(reverse("approvals")).status_code, 403)
        self.assertEqual(self.client_as(self.accountant).get(reverse("approvals")).status_code, 403)
        menu = self.client.get(reverse("payment_queue")).context["nav_menu"]
        self.assertNotIn("approvals", [g["key"] for g in menu])

    def test_pages_render(self):
        self.send_all()
        self.client.force_login(self.accountant)
        for url in (reverse("payment_queue") + "?tab=payroll", reverse("payment_queue") + "?tab=paid",
                    self.payment("net").get_absolute_url(), self.payment("nssf").get_absolute_url()):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.force_login(self.director)
        for url in (reverse("approvals"), reverse("approvals") + "?tab=approved",
                    reverse("approvals") + "?tab=cancelled", reverse("approvals") + "?kind=payment",
                    self.payroll.get_absolute_url(), reverse("dashboard")):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertContains(self.client.get(self.payroll.get_absolute_url()), "NSSF contributions")


class PaymentAccountFormTests(TestCase):
    def setUp(self):
        self.admin = Employee.objects.create_superuser("admin@corp.test", "x", first_name="Ada", last_name="Admin")
        self.emp = Employee.objects.create_user("e@corp.test", "x", first_name="Eli", last_name="Mushi")
        self.client.force_login(self.admin)

    def post(self, **extra):
        data = {"first_name": "Eli", "last_name": "Mushi", "email": "e@corp.test", "employment_type": "full_time",
                "date_joined": "2026-01-01", "is_active": "on", "deduct_nssf": "on",
                "deductions-TOTAL_FORMS": "0", "deductions-INITIAL_FORMS": "0", "deductions-MIN_NUM_FORMS": "0",
                "deductions-MAX_NUM_FORMS": "1000"}
        data.update(extra)
        return self.client.post(reverse("employee_edit", args=[self.emp.pk]), data)

    def test_saves_bank_and_mobile_money(self):
        r = self.post(bank_account_number="0152 0000 1111")
        self.assertEqual(r.status_code, 200)  # the bank is required with an account number
        self.assertContains(r, "Which bank holds this account?")
        self.post(bank_name="CRDB Bank", bank_account_number=" 0152  0000 1111 ",
                  mobile_money_network="M-Pesa", mobile_money_number="0754 000 222")
        self.emp.refresh_from_db()
        self.assertEqual((self.emp.bank_account_number, self.emp.mobile_money_number),
                         ("0152 0000 1111", "+255754000222"))
        self.assertEqual(self.emp.pay_to()["method"], "bank")
        profile = self.client.get(self.emp.get_absolute_url())
        self.assertContains(profile, "Salary paid to")
