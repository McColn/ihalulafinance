from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.models import CompanySettings, Notification
from employees.models import Employee
from payments.models import PaymentRequest
from payments.tests import FlowBase, make_role

from . import services as svc
from .models import BudgetAdjustment, BudgetLine, BudgetPeriod, suggested_period


class PeriodDateTests(FlowBase):
    def test_periods_follow_the_settings(self):
        company = CompanySettings.load()
        company.budget_start_month, company.budget_months = 7, 12
        self.assertEqual(suggested_period(company, date(2026, 12, 23)),
                         (date(2026, 7, 1), date(2027, 6, 30), "FY 2026/27"))
        self.assertEqual(suggested_period(company, date(2026, 3, 5)),
                         (date(2025, 7, 1), date(2026, 6, 30), "FY 2025/26"))
        company.budget_start_month = 1
        self.assertEqual(suggested_period(company, date(2026, 12, 23))[2], "FY 2026")
        company.budget_months = 6
        self.assertEqual(suggested_period(company, date(2026, 12, 23))[:2], (date(2026, 7, 1), date(2026, 12, 31)))
        company.budget_months = 3
        self.assertEqual(suggested_period(company, date(2026, 2, 10))[:2], (date(2026, 1, 1), date(2026, 3, 31)))

    def test_periods_cannot_overlap(self):
        today = timezone.localdate()
        BudgetPeriod.objects.create(name="A", start_date=today - timedelta(days=10), end_date=today + timedelta(days=10))
        clash = BudgetPeriod(name="B", start_date=today, end_date=today + timedelta(days=40))
        with self.assertRaises(ValidationError):
            clash.full_clean()


class BudgetBase(FlowBase):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.period = BudgetPeriod.objects.create(name="FY test", start_date=today - timedelta(days=30),
                                                  end_date=today + timedelta(days=300))
        self.supplies = BudgetLine.objects.create(period=self.period, department=self.ops, name="Office supplies",
                                                  category="supplies", planned=Decimal("1000000"))
        self.travel = BudgetLine.objects.create(period=self.period, department=self.ops, name="Travel",
                                                category="travel", planned=Decimal("300000"))
        self.sales_line = BudgetLine.objects.create(period=self.period, department=self.sales, name="Marketing",
                                                    category="services", planned=Decimal("500000"))
        self.budget_role = make_role("Budget officer", "budgets.view_budget", "budgets.manage_budget",
                                     "budgets.adjust_budget")
        self.accountant.groups.add(self.budget_role)

    def line(self, line):
        return svc.line_with_figures(line.pk)


class RequestChargingTests(BudgetBase):
    def test_request_must_name_a_budget_item_of_the_department(self):
        self.as_(self.staff)
        page = self.client.get(reverse("request_list") + "?new=1")
        self.assertContains(page, "Office supplies — 1,000,000 left")
        self.assertNotContains(page, "Marketing")  # another department's item
        r = self.client.post(reverse("request_new"), {"title": "Toner", "amount": "250000", "purpose": "Out of toner",
                                                      "send_to": self.manager.pk})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(PaymentRequest.objects.exists())
        r = self.client.post(reverse("request_new"), {"title": "Toner", "amount": "250000", "purpose": "Out",
                                                      "send_to": self.manager.pk, "budget_line": self.sales_line.pk})
        self.assertFalse(PaymentRequest.objects.exists())

        req = self.create(budget_line=self.supplies.pk, category="travel")
        self.assertEqual(req.budget_line, self.supplies)
        self.assertEqual(req.category, "supplies")  # the kind of expense comes from the item

    def test_department_is_the_users_own_and_fixed(self):
        from payments.forms import RequestForm
        form = RequestForm(user=self.staff)
        dept = form.fields["department"]
        self.assertTrue(dept.disabled)
        self.assertEqual(form.initial.get("department", dept.initial), self.ops.pk)
        self.assertEqual(set(form.fields["budget_line"].queryset), {self.supplies, self.travel})
        self.as_(self.staff)
        page = self.client.get(reverse("request_list") + "?new=1")
        self.assertContains(page, "data-budget-department")
        # Sending another department is ignored: the request stays on their own department's budget.
        r = self.client.post(reverse("request_new"), {"title": "Ads", "amount": "1000", "purpose": "x",
                                                      "send_to": self.manager.pk, "department": self.sales.pk,
                                                      "budget_line": self.sales_line.pk})
        self.assertFalse(PaymentRequest.objects.exists())

    def test_without_a_department_nothing_can_be_requested(self):
        Employee.objects.filter(pk=self.staff.pk).update(department=None)
        self.as_(self.staff)
        text = "Provide this employee&#x27;s department in their profile first."
        page = self.client.get(reverse("request_list") + "?new=1")
        self.assertContains(page, "department in their profile first.")
        self.assertNotContains(page, "Office supplies —")
        r = self.client.post(reverse("request_new"), {"title": "T", "amount": "10", "purpose": "x", "send_to": self.manager.pk,
                                                      "department": self.ops.pk, "budget_line": self.supplies.pk})
        self.assertContains(r, text)
        self.assertFalse(PaymentRequest.objects.exists())

    def test_budget_viewers_choose_the_department_and_see_its_items(self):
        from payments.forms import RequestForm
        form = RequestForm(user=self.accountant)
        dept = form.fields["department"]
        self.assertFalse(dept.disabled)
        self.assertEqual(set(dept.queryset), {self.ops, self.sales} | ({self.accountant.department} if self.accountant.department_id else set()))
        html = str(form["budget_line"])
        self.assertIn(f'data-department="{self.sales.pk}"', html)
        bound = RequestForm({"title": "Ads", "amount": "1000", "purpose": "x", "department": self.sales.pk,
                             "budget_line": self.supplies.pk}, user=self.accountant)
        self.assertEqual(set(bound.fields["budget_line"].queryset), {self.sales_line})
        bound.is_valid()
        self.assertIn("budget_line", bound.errors)  # an Operations item is not in Sales
        bound = RequestForm({"title": "Ads", "amount": "1000", "purpose": "x", "department": self.sales.pk,
                             "budget_line": self.sales_line.pk}, user=self.accountant)
        bound.is_valid()
        self.assertNotIn("budget_line", bound.errors)
        self.assertNotIn("department", bound.errors)

    def test_open_requests_reserve_paid_ones_use_cancelled_ones_give_back(self):
        req = self.create(budget_line=self.supplies.pk, amount="400000")
        line = self.line(self.supplies)
        self.assertEqual((line.reserved_amount, line.used_amount, line.available),
                         (Decimal("400000"), Decimal("0"), Decimal("600000")))
        self.act(self.manager, req, "forward", send_to=self.director.pk, note="ok")
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        self.act(self.accountant, req, "prepare", method="cash")
        self.act(self.accountant, req, "release")
        req.refresh_from_db()
        self.assertEqual(req.status, PaymentRequest.Status.PAID)
        line = self.line(self.supplies)
        self.assertEqual((line.reserved_amount, line.used_amount, line.balance),
                         (Decimal("0"), Decimal("400000"), Decimal("600000")))
        self.assertEqual(req.expenses.first().category, "supplies")

        other = self.create(budget_line=self.supplies.pk, amount="100000")
        self.assertEqual(self.line(self.supplies).available, Decimal("500000"))
        self.act(self.staff, other, "cancel", reason="Not needed")
        self.assertEqual(self.line(self.supplies).available, Decimal("600000"))

    def test_cannot_ask_for_more_than_is_left(self):
        self.create(budget_line=self.travel.pk, amount="200000")
        self.as_(self.staff)
        r = self.client.post(reverse("request_new"), {"title": "Trip", "amount": "150000", "purpose": "Visit",
                                                      "send_to": self.manager.pk, "budget_line": self.travel.pk})
        self.assertContains(r, "Only 100,000 is left on “Travel”")
        self.assertEqual(PaymentRequest.objects.count(), 1)
        self.create(budget_line=self.travel.pk, amount="100000")  # exactly what is left
        line = self.line(self.travel)
        self.assertEqual(line.available, 0)
        self.assertEqual(line.state, "finished")
        # A finished item cannot be picked and is refused.
        page = self.client.get(reverse("request_list") + "?new=1")
        self.assertContains(page, "Travel — finished")
        r = self.client.post(reverse("request_new"), {"title": "Trip", "amount": "1000", "purpose": "Visit",
                                                      "send_to": self.manager.pk, "budget_line": self.travel.pk})
        self.assertEqual(PaymentRequest.objects.count(), 2)

    def test_the_last_check_happens_when_saving(self):
        """Two people filling in the form at once cannot both take the last of an item."""
        from payments import services as flow
        req = PaymentRequest(title="Trip", amount=Decimal("350000"), purpose="x", budget_line=self.travel)
        with self.assertRaises(flow.OverBudget):
            flow.submit(req, self.staff, self.manager)
        self.assertFalse(PaymentRequest.objects.exists())
        closed = PaymentRequest(title="Trip", amount=Decimal("1000"), purpose="x")
        with self.assertRaises(flow.OverBudget):  # a budget is open, so an item is required
            flow.submit(closed, self.staff, self.manager)

    def test_reviewers_see_the_budget_at_every_step(self):
        req = self.create(budget_line=self.supplies.pk, amount="250000")
        for user in (self.manager, self.staff):
            self.as_(user)
            page = self.client.get(req.get_absolute_url())
            self.assertContains(page, "Left before this request")
            self.assertContains(page, "Left after this request")
            self.assertContains(page, "750,000")

    def test_no_budget_needed_before_one_is_planned(self):
        BudgetPeriod.objects.all().delete()
        req = self.create(category="travel")
        self.assertIsNone(req.budget_line)
        self.assertEqual(req.category, "travel")

    def test_closed_or_ended_periods_take_no_requests(self):
        self.period.is_closed = True
        self.period.save()
        self.assertIsNone(svc.open_period())
        req = self.create(category="supplies")  # nothing open: no item needed
        self.assertIsNone(req.budget_line)


class AdjustmentTests(BudgetBase):
    def test_adding_funds_reopens_a_finished_item_and_is_recorded(self):
        self.create(budget_line=self.travel.pk, amount="300000")
        self.assertEqual(self.line(self.travel).state, "finished")
        self.as_(self.staff)
        r = self.client.post(reverse("budget_line_adjust", args=[self.travel.pk]),
                             {"kind": "add", "amount": "200,000", "reason": "More visits"})
        self.assertEqual(r.status_code, 403)  # staff cannot add funds

        self.ops.head = self.manager
        self.ops.save()
        self.as_(self.accountant)
        r = self.client.post(reverse("budget_line_adjust", args=[self.travel.pk]),
                             {"kind": "add", "amount": "200,000", "reason": "More visits"})
        self.assertRedirects(r, self.travel.get_absolute_url())
        change = BudgetAdjustment.objects.get()
        self.assertEqual((change.amount, change.created_by), (Decimal("200000"), self.accountant))
        line = self.line(self.travel)
        self.assertEqual((line.planned, line.added_amount, line.total, line.available),
                         (Decimal("300000"), Decimal("200000"), Decimal("500000"), Decimal("200000")))
        self.assertTrue(Notification.objects.filter(recipient=self.manager, text__contains="added").exists())
        self.create(budget_line=self.travel.pk, amount="150000")

    def test_reductions_cannot_go_below_what_is_used_or_reserved(self):
        self.create(budget_line=self.supplies.pk, amount="700000")
        self.as_(self.accountant)
        r = self.client.post(reverse("budget_line_adjust", args=[self.supplies.pk]),
                             {"kind": "reduce", "amount": "400000", "reason": "Cut"})
        self.assertContains(r, "at most TZS 300,000")
        self.assertFalse(BudgetAdjustment.objects.exists())
        self.client.post(reverse("budget_line_adjust", args=[self.supplies.pk]),
                         {"kind": "reduce", "amount": "300000", "reason": "Cut"})
        self.assertEqual(self.line(self.supplies).available, 0)
        r = self.client.post(reverse("budget_line_adjust", args=[self.supplies.pk]),
                             {"kind": "add", "amount": "50000", "reason": ""})
        self.assertEqual(BudgetAdjustment.objects.count(), 1)  # a reason is required

    def test_planned_amount_cannot_drop_below_what_is_taken(self):
        self.create(budget_line=self.supplies.pk, amount="700000")
        self.as_(self.accountant)
        url = reverse("budget_line_save") + f"?period={self.period.pk}&edit={self.supplies.pk}"
        data = {"department": self.ops.pk, "name": "Office supplies", "category": "supplies", "planned": "500000"}
        self.assertContains(self.client.post(url, data), "At least 700,000.00 is needed")
        data["planned"] = "800000"
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.line(self.supplies).planned, Decimal("800000"))


class PageTests(BudgetBase):
    def test_tracking_figures_and_downloads(self):
        self.create(budget_line=self.supplies.pk, amount="400000")
        svc.adjust(self.travel, self.accountant, Decimal("100000"), "Extra trip")
        self.as_(self.accountant)
        r = self.client.get(reverse("budget_overview"))
        self.assertContains(r, "Budget tracking")
        totals = r.context["totals"]
        self.assertEqual(totals["planned"], Decimal("1800000"))
        self.assertEqual(totals["added_amount"], Decimal("100000"))
        self.assertEqual(totals["total"], Decimal("1900000"))
        self.assertEqual(totals["reserved_amount"], Decimal("400000"))
        self.assertEqual(totals["balance"], Decimal("1900000"))
        self.assertEqual(totals["available"], Decimal("1500000"))
        r = self.client.get(reverse("budget_overview") + f"?department={self.sales.pk}")
        self.assertEqual([g["department"] for g in r.context["groups"]], [self.sales])
        for url in [reverse("budget_overview") + "?export=xlsx", reverse("budget_adjustments") + "?export=xlsx"]:
            r = self.client.get(url)
            self.assertTrue(r["Content-Type"].startswith("application/vnd.openxmlformats"), url)
        for url in [reverse("budget_adjustments"), reverse("budget_periods"),
                    reverse("budget_line", args=[self.travel.pk]), reverse("budget_overview") + "?edit=%d" % self.travel.pk]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertContains(self.client.get(reverse("budget_adjustments")), "Extra trip")

    def test_who_sees_what(self):
        self.as_(self.staff)
        for url in [reverse("budget_overview"), reverse("budget_periods"), reverse("budget_line", args=[self.supplies.pk])]:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        # A head of department sees their own department's budget only.
        self.as_(self.sales_head)
        r = self.client.get(reverse("budget_overview"))
        self.assertEqual([g["department"] for g in r.context["groups"]], [self.sales])
        self.assertEqual(self.client.get(reverse("budget_line", args=[self.sales_line.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("budget_line", args=[self.supplies.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("budget_periods")).status_code, 403)
        self.assertIsNone(r.context["line_form"])

    def test_heads_read_every_request_charged_to_their_budget(self):
        req = self.create(budget_line=self.supplies.pk,
                          attachment=SimpleUploadedFile("quote.pdf", b"%PDF-1.4", "application/pdf"))
        url, file = req.get_absolute_url(), reverse("step_attachment", args=[req.steps.get().pk])
        head = self.outsider  # took no part in the request
        self.as_(head)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.ops.head = head
        self.ops.save()
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(self.client.get(file).status_code, 200)
        self.assertContains(self.client.get(reverse("request_list")), req.number)
        # Reading only: no buttons, and sending an action anyway changes nothing.
        actions = {"forward": {"send_to": self.director.pk}, "approve": {"payer": self.accountant.pk},
                   "cancel": {"reason": "No"}, "receipt": {},
                   "prepare": {"method": "cash", "account_name": "X"}, "release": {"code": "123456"}}
        for name in ["can_forward", "can_approve", "can_cancel", "can_prepare", "can_release", "can_upload_receipt"]:
            self.assertFalse(page.context[name], name)
        for status in ["in_review", "approved", "ready"]:
            PaymentRequest.objects.filter(pk=req.pk).update(status=status)
            for action, data in actions.items():
                self.client.post(reverse("request_act", args=[req.pk, action]), data)
            now = PaymentRequest.objects.get(pk=req.pk)
            self.assertEqual((now.status, now.holder_id, now.steps.count()), (status, self.manager.pk, 1))
        self.assertFalse(req.participants.filter(pk=head.pk).exists())
        # Another department's head cannot open it, nor can this one after leaving the post.
        self.as_(self.sales_head)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(file).status_code, 404)
        self.ops.head = None
        self.ops.save()
        self.as_(head)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_items_and_periods_are_managed(self):
        self.as_(self.accountant)
        r = self.client.post(reverse("budget_line_save") + f"?period={self.period.pk}",
                             {"department": self.sales.pk, "name": "Events", "category": "services",
                              "planned": "2,000,000"})
        self.assertEqual(r.status_code, 302)
        r = self.client.post(reverse("budget_line_save") + f"?period={self.period.pk}",
                             {"department": self.sales.pk, "name": "events", "category": "services", "planned": "1"})
        self.assertContains(r, "already has an item called")
        events = BudgetLine.objects.get(name="Events")
        self.client.post(reverse("budget_line_delete", args=[events.pk]))
        self.assertFalse(BudgetLine.objects.filter(pk=events.pk).exists())
        self.create(budget_line=self.supplies.pk)
        self.as_(self.accountant)
        self.client.post(reverse("budget_line_delete", args=[self.supplies.pk]))
        self.assertTrue(BudgetLine.objects.filter(pk=self.supplies.pk).exists())  # has a request

        # The next period, with the items copied.
        r = self.client.get(reverse("budget_periods"))
        initial = r.context["form"].initial
        self.assertEqual(initial["start_date"], self.period.end_date + timedelta(days=1))
        r = self.client.post(reverse("budget_periods"), {
            "name": "FY next", "start_date": initial["start_date"], "end_date": initial["end_date"],
            "copy_from": self.period.pk})
        nxt = BudgetPeriod.objects.get(name="FY next")
        self.assertEqual(nxt.lines.count(), 3)
        self.assertEqual(nxt.state, "upcoming")
        r = self.client.post(reverse("budget_periods"), {"name": "Clash", "start_date": initial["start_date"],
                                                         "end_date": initial["end_date"]})
        self.assertContains(r, "overlap")
        self.client.post(reverse("budget_period_delete", args=[self.period.pk]))
        self.assertTrue(BudgetPeriod.objects.filter(pk=self.period.pk).exists())  # has requests
        self.client.post(reverse("budget_period_delete", args=[nxt.pk]))
        self.assertFalse(BudgetPeriod.objects.filter(pk=nxt.pk).exists())

    def test_finished_items_badge_for_accountants(self):
        from core.navigation import BADGES
        self.create(budget_line=self.travel.pk, amount="300000")
        self.assertEqual(BADGES["budgets_finished"](self.accountant), 1)
        self.assertEqual(BADGES["budgets_finished"](self.staff), 0)


class SeedTests(FlowBase):
    def test_seed_budget(self):
        out = StringIO()
        call_command("seed_budget", stdout=out)
        self.assertIn("items for", out.getvalue())
        self.assertTrue(BudgetLine.objects.exists())
        call_command("seed_budget", stdout=out)  # second time: nothing to do
        self.assertEqual(BudgetPeriod.objects.count(), 1)
        call_command("seed_budget", "--reset", stdout=out)
        self.assertEqual(BudgetPeriod.objects.count(), 1)
