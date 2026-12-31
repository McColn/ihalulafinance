import shutil
import tempfile
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.models import Notification
from datetime import timedelta

from employees import ranks
from employees.models import ActingAssignment, Department, Employee, LeadershipRank
from finance.models import Expense

from .models import PaymentRequest, RequestStep

MEDIA = tempfile.mkdtemp(prefix="cms-test-media-")
PRIVATE = MEDIA + "/private"


def make_role(name, *keys):
    perms = catalog_permissions()
    role = Role.objects.create(name=name)
    role.permissions.set([perms[k] for k in keys])
    return role


@override_settings(MEDIA_ROOT=MEDIA, PRIVATE_MEDIA_ROOT=PRIVATE)
class FlowBase(TestCase):
    """People in departments with ranks, and helpers to drive a dokezo."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        mk = lambda email, first, **kw: Employee.objects.create_user(email, "x", first_name=first, last_name="T", **kw)
        R = {r.name.split()[0]: r for r in LeadershipRank.objects.all()}  # Staff, Supervisor, Head, Director
        self.ops = Department.objects.create(name="Operations")
        self.sales = Department.objects.create(name="Sales")
        self.finance = Department.objects.create(name="Finance")
        self.director = mk("d@corp.test", "Dora", job_title="Director", rank=R["Director"])
        self.manager = mk("m@corp.test", "Musa", job_title="Manager", manager=self.director, department=self.ops, rank=R["Head"])
        self.staff = mk("s@corp.test", "Sara", job_title="Officer", manager=self.manager, department=self.ops)
        self.accountant = mk("a@corp.test", "Abdul", job_title="Accountant", department=self.finance)
        self.outsider = mk("o@corp.test", "Omar", department=self.sales)
        self.sales_head = mk("sh@corp.test", "Salim", job_title="Head of Sales", department=self.sales)
        self.sales.head = self.sales_head
        self.sales.save()
        self.auditor = mk("au@corp.test", "Aisha")
        self.auditor.groups.add(make_role("Auditor", "payments.view_all_requests"))
        self.payer2 = mk("p2@corp.test", "Paula")
        cashiers = make_role("Accountant", "payments.process_payment")
        self.accountant.groups.add(cashiers)
        self.payer2.groups.add(cashiers)

    def as_(self, user):
        self.client.force_login(user)

    def create(self, **extra):
        self.as_(self.staff)
        data = {"title": "Printer toner", "category": "supplies", "amount": "250000", "purpose": "The Finance printer is out of toner.",
                "send_to": self.manager.pk}
        data.update(extra)
        r = self.client.post(reverse("request_new"), data)
        req = PaymentRequest.objects.latest("pk")
        self.assertRedirects(r, req.get_absolute_url())
        return req

    def act(self, user, req, action, **data):
        self.as_(user)
        if action == "release" and "code" not in data:
            # The final payment is confirmed with the SMS code: ask for one, then type it.
            from core import sms
            sms.outbox.clear()
            with override_settings(SMS_BACKEND="locmem"):
                self.client.post(reverse("request_code", args=[req.pk]))
            if sms.outbox:
                data["code"] = sms.outbox[-1]["text"][:6]
        return self.client.post(reverse("request_act", args=[req.pk, action]), data)


@override_settings(MEDIA_ROOT=MEDIA, PRIVATE_MEDIA_ROOT=PRIVATE)
class PaymentRequestFlowTests(FlowBase):
    def test_full_flow_to_payment(self):
        req = self.create(attachment=SimpleUploadedFile("quote.pdf", b"%PDF-1.4 quote", "application/pdf"))
        self.assertEqual(req.holder, self.manager)
        self.assertEqual(req.status, "in_review")
        self.assertTrue(req.number.startswith("DKZ-"))
        self.assertEqual(Notification.objects.filter(recipient=self.manager).count(), 1)

        # The manager recommends and tags the director.
        self.act(self.manager, req, "forward", send_to=self.director.pk, note="Recommended.")
        req.refresh_from_db()
        self.assertEqual(req.holder, self.director)
        self.assertTrue(Notification.objects.filter(recipient=self.director).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.staff).exists())  # requester kept informed

        # The director sees the whole thread, including the first minute.
        self.as_(self.director)
        page = self.client.get(req.get_absolute_url()).content.decode()
        self.assertIn("The Finance printer is out of toner.", page)
        self.assertIn("Recommended.", page)
        self.assertIn("quote.pdf", page)

        # Final approval, tagging the person who will pay.
        self.act(self.director, req, "approve", payer=self.accountant.pk, note="Approved, pay.")
        req.refresh_from_db()
        self.assertEqual(req.status, "approved")
        self.assertEqual(req.approved_by, self.director)
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, url=req.get_absolute_url()).exists())

        # The accountant sees it in payment initiation and prepares the payment; nothing is paid yet.
        self.as_(self.accountant)
        self.assertContains(self.client.get(reverse("payment_queue")), "Printer toner")
        self.act(self.accountant, req, "prepare", method="bank", institution="CRDB Bank",
                 account_name="OFFICE MART", account_number="0150 2233 44", reference="INV-77")
        req.refresh_from_db()
        self.assertEqual((req.status, req.holder, req.prepared_by), ("ready", self.accountant, self.accountant))
        self.assertEqual(req.pay_account_number, "0150 2233 44")
        # The system makes the reference; one that is sent anyway is ignored, and correcting keeps it.
        reference = f"PAY-{timezone.localdate():%Y}-{req.pk:04d}"
        self.assertEqual(req.payment_reference, reference)
        self.assertNotContains(self.client.get(req.get_absolute_url()), 'name="reference"')
        self.act(self.accountant, req, "prepare", method="bank", institution="CRDB Bank",
                 account_name="OFFICE MART", account_number="0150 2233 44")
        req.refresh_from_db()
        self.assertEqual(req.payment_reference, reference)
        self.assertFalse(Expense.objects.exists())
        # It does not go back to the director, who cannot pay it either.
        self.as_(self.director)
        self.assertEqual(self.client.get(reverse("approvals")).context["new_count"], 0)
        self.act(self.director, req, "release", code="123456")
        req.refresh_from_db()
        self.assertEqual(req.status, "ready")

        # The accountant completes it with the SMS code, which records the expense.
        with override_settings(SMS_BACKEND="locmem"):
            self.act(self.accountant, req, "release", note="Paid.")
        req.refresh_from_db()
        self.assertEqual((req.status, req.paid_by), ("paid", self.accountant))
        told = Notification.objects.filter(recipient=self.director, text__contains="which you approved").get()
        self.assertIn("0150 2233 44", told.text)  # the director is told where the money went
        self.as_(self.director)
        roles = [s["role"] for s in self.client.get(req.get_absolute_url()).context["stages"]]
        self.assertEqual(roles, ["Requested", "Recommended", "Approved", "Paid"])
        expense = Expense.objects.get(payment_request=req)
        self.assertEqual(expense.amount, Decimal("250000"))
        self.assertEqual(expense.source, "request")
        self.assertEqual(expense.payee, "OFFICE MART")
        self.assertEqual(list(req.steps.values_list("action", flat=True)),
                         ["submitted", "forwarded", "approved", "prepared", "prepared", "paid"])
        # Paying twice is refused.
        with override_settings(SMS_BACKEND="locmem"):
            self.act(self.accountant, req, "release")
        self.assertEqual(Expense.objects.filter(payment_request=req).count(), 1)

    def test_only_participants_and_auditors_can_see(self):
        req = self.create(attachment=SimpleUploadedFile("quote.pdf", b"%PDF-1.4", "application/pdf"))
        step = req.steps.get()
        url = req.get_absolute_url()
        self.as_(self.outsider)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(reverse("step_attachment", args=[step.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("request_list")), req.number)
        # The director has not been tagged yet, so cannot see it either.
        self.as_(self.director)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.as_(self.auditor)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get(reverse("request_list")), req.number)
        self.as_(self.manager)
        self.assertEqual(self.client.get(reverse("step_attachment", args=[step.pk])).status_code, 200)

    def test_only_a_director_approves_and_paying_needs_payment_initiation(self):
        req = self.create()
        # Not the holder: nothing happens.
        self.act(self.staff, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        req.refresh_from_db()
        self.assertEqual((req.holder, req.status), (self.manager, "in_review"))
        # A head of department recommends but cannot give the final approval.
        self.as_(self.manager)
        page = self.client.get(req.get_absolute_url()).content.decode()
        self.assertNotIn('data-act-panel="approve"', page)
        self.act(self.manager, req, "approve", payer=self.accountant.pk)
        req.refresh_from_db()
        self.assertEqual(req.status, "in_review")
        self.act(self.manager, req, "forward", send_to=self.director.pk, note="Recommended.")
        # The director approves, and may only tag someone with "Payment initiation".
        self.as_(self.director)
        page = self.client.get(req.get_absolute_url()).content.decode()
        page = page[page.index('data-act-panel="approve"'):page.index('data-act-panel="forward"')]
        self.assertIn('data-name="Abdul T"', page)
        self.assertNotIn('data-name="Omar T"', page)
        r = self.act(self.director, req, "approve", payer=self.outsider.pk)
        self.assertEqual(r.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, "in_review")
        self.act(self.director, req, "approve", payer=self.accountant.pk, note="Approved.")
        req.refresh_from_db()
        self.assertEqual((req.status, req.holder, req.approved_by), ("approved", self.accountant, self.director))
        # Without the permission: no payment initiation page, no paying.
        self.as_(self.staff)
        self.assertEqual(self.client.get(reverse("payment_queue")).status_code, 403)
        self.assertNotIn("treasury", [g["key"] for g in self.client.get(reverse("request_list")).context["nav_menu"]])
        self.act(self.manager, req, "prepare", method="cash")
        req.refresh_from_db()
        self.assertEqual(req.status, "approved")
        # Any payment officer sees it (even untagged) and may prepare the payment.
        self.as_(self.payer2)
        r = self.client.get(reverse("payment_queue"))
        self.assertEqual(r.context["waiting"], [req])
        self.assertEqual({g["key"]: g for g in r.context["nav_menu"]}["treasury"]["badge"], 1)
        self.assertEqual(self.client.get(req.get_absolute_url()).status_code, 200)
        self.act(self.payer2, req, "prepare", method="cash", account_name="Petty cash")
        req.refresh_from_db()
        self.assertEqual((req.status, req.prepared_by, req.holder), ("ready", self.payer2, self.payer2))

    def test_stages_read_bottom_to_top(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.as_(self.director)
        html = self.client.get(req.get_absolute_url()).content.decode()
        card = html[html.index('class="stage-list"'):]
        # Latest desk (the director, "You") first, the requester last.
        self.assertLess(card.index("You"), card.index("Musa T"))
        self.assertLess(card.index("Musa T"), card.index("Sara T"))

    def test_anyone_in_the_chain_can_cancel_with_a_reason(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        Notification.objects.all().delete()
        r = self.act(self.staff, req, "cancel", reason="")
        self.assertEqual(r.status_code, 200)  # reason required
        self.act(self.staff, req, "cancel", reason="No longer needed.")
        req.refresh_from_db()
        self.assertEqual(req.status, "cancelled")
        self.assertEqual(set(Notification.objects.values_list("recipient", flat=True)),
                         {self.manager.pk, self.director.pk})
        # An outsider cannot cancel.
        req2 = self.create()
        self.as_(self.outsider)
        self.assertEqual(self.client.post(reverse("request_act", args=[req2.pk, "cancel"]),
                                          {"reason": "x"}).status_code, 404)

    def test_amount_accepts_thousands_separators(self):
        req = self.create(amount="1,250,000.50")
        self.assertEqual(req.amount, Decimal("1250000.50"))
        self.as_(self.staff)
        page = self.client.get(reverse("request_list"), {"new": "1"}).content.decode()
        self.assertIn('inputmode="decimal"', page)
        self.assertIn("data-money", page)
        r = self.client.post(reverse("request_new"), {"title": "X", "category": "other", "amount": "12,3a4",
                                                      "purpose": "Z", "send_to": self.manager.pk})
        self.assertIn("amount", r.context["form"].errors)
        self.assertContains(r, 'value="12,3a4"')  # what was typed is kept, with its error

    def test_validation(self):
        self.as_(self.staff)
        r = self.client.post(reverse("request_new"), {
            "title": "X", "category": "other", "amount": "0", "purpose": "Z", "send_to": self.staff.pk,
            "attachment": SimpleUploadedFile("run.exe", b"MZ", "application/octet-stream")})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "data-open-on-load")  # popup reopens with the errors
        errors = r.context["form"].errors
        self.assertEqual(set(errors), {"amount", "send_to", "attachment"})
        self.assertFalse(PaymentRequest.objects.exists())

    def test_inbox_badges_and_notifications(self):
        req = self.create()
        self.as_(self.manager)
        r = self.client.get(reverse("request_inbox"))
        self.assertContains(r, req.title)
        menu = {c["url"]: c["badge"] for g in r.context["nav_menu"] for c in g["children"]}
        requests_link = next(g for g in r.context["nav_menu"] if g["key"] == "requests")
        self.assertTrue(requests_link["link"])
        self.assertEqual(requests_link["children"], [])  # one link, no submenu
        self.assertEqual(requests_link["badge"], 1)
        self.assertEqual(menu["notifications"], 1)
        self.assertEqual(r.context["unread_notifications"], 1)
        n = Notification.objects.get(recipient=self.manager)
        self.assertRedirects(self.client.get(reverse("notification_open", args=[n.pk])), req.get_absolute_url())
        n.refresh_from_db()
        self.assertFalse(n.is_unread)
        # Someone else cannot open it.
        self.as_(self.staff)
        self.assertEqual(self.client.get(reverse("notification_open", args=[n.pk])).status_code, 404)
        self.as_(self.manager)
        Notification.objects.create(recipient=self.manager, text="x")
        self.client.post(reverse("notifications_read_all"))
        self.assertFalse(Notification.objects.filter(recipient=self.manager, read_at__isnull=True).exists())

    def test_pages_render(self):
        req = self.create()
        self.as_(self.staff)
        for name in ("request_list", "request_inbox", "request_mine", "request_involved", "notifications"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        # The new-request form is a popup on the list, with a type-to-search "Send to".
        self.assertRedirects(self.client.get(reverse("request_new")), reverse("request_list") + "?new=1")
        page = self.client.get(reverse("request_list"), {"new": "1"}).content.decode()
        self.assertIn('id="new-dokezo"', page)
        for gone in ('name="payee"', 'name="payee_details"', 'name="needed_by"'):
            self.assertNotIn(gone, page)
        self.assertIn("data-open-on-load", page)
        self.assertIn("data-person-picker", page)
        self.assertIn(f'value="{self.manager.pk}" data-picker-value', page)  # supervisor pre-chosen
        self.assertNotIn('data-name="Dora T"', page)  # no skipping the head of department
        self.assertNotIn('data-name="Salim T"', page)  # nor tagging another department
        self.assertNotIn('data-name="Sara T"', page)  # cannot send it to yourself
        self.assertContains(self.client.get(reverse("request_mine"), {"q": req.number}), req.title)
        self.assertNotContains(self.client.get(reverse("request_mine"), {"q": "nothing-like-it"}), req.number)
        self.assertEqual(RequestStep.objects.count(), 1)


@override_settings(MEDIA_ROOT=MEDIA, PRIVATE_MEDIA_ROOT=PRIVATE)
class RankFlowTests(FlowBase):
    """Strict next-rank tagging and acting (Ag. / Kaimu) leaders."""

    def test_staff_go_up_one_rank_inside_their_department(self):
        R = {r.name.split()[0]: r for r in LeadershipRank.objects.all()}  # Staff, Supervisor, Head, Director
        sup = Employee.objects.create_user("sup@corp.test", "x", first_name="Suzi", last_name="T",
                                           department=self.ops, rank=R["Supervisor"])
        desks = lambda p: [d.pk for d, _ in ranks.next_desks(p)]
        self.assertEqual(desks(self.staff), [sup.pk])  # supervisor first, no skipping to the head
        self.assertEqual(desks(sup), [self.manager.pk])
        self.assertEqual(desks(self.manager), [self.director.pk])
        self.assertEqual(desks(self.outsider), [self.sales_head.pk])  # department head by Department.head
        self.assertEqual(desks(self.accountant), [self.director.pk])  # no leader in Finance: straight to directors
        self.assertEqual(desks(self.director), [])  # nobody above; others' directors only
        # Skipping a rank or tagging across departments is refused by the server too.
        self.as_(self.staff)
        for bad in (self.manager, self.director, self.sales_head):
            r = self.client.post(reverse("request_new"), {"title": "X", "category": "other", "amount": "10",
                                                          "purpose": "Z", "send_to": bad.pk})
            self.assertIn("send_to", r.context["form"].errors, bad)
        self.assertFalse(PaymentRequest.objects.exists())

    def test_payment_officers_pass_on_to_each_other(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        self.act(self.accountant, req, "forward", send_to=self.outsider.pk)
        req.refresh_from_db()
        self.assertEqual(req.holder, self.accountant)
        self.act(self.accountant, req, "forward", send_to=self.payer2.pk, note="Please pay, I am off today.")
        req.refresh_from_db()
        self.assertEqual((req.status, req.holder), ("approved", self.payer2))

    def test_acting_leader_takes_the_desk(self):
        today = timezone.localdate()
        ag = ActingAssignment.objects.create(leader=self.manager, acting=self.outsider,
                                             start_date=today, end_date=today + timedelta(days=3))
        # While the manager is away, the request goes to the acting person instead.
        self.assertEqual(ranks.next_desks(self.staff), [(self.outsider, self.manager)])
        req = self.create(send_to=self.outsider.pk)
        self.assertEqual(req.holder, self.outsider)
        step = req.steps.get()
        self.assertEqual(step.to_acting_for, self.manager)
        # The acting person forwards on the manager's behalf, labelled Ag.
        self.as_(self.outsider)
        self.assertContains(self.client.get(req.get_absolute_url()), "acting for")
        self.act(self.outsider, req, "forward", send_to=self.director.pk, note="Ag. recommends.")
        req.refresh_from_db()
        self.assertEqual(req.holder, self.director)
        self.assertEqual(req.steps.latest("pk").acting_for, self.manager)
        # Once it ends, the manager is back and the stand-in is not offered.
        ag.end_date = today - timedelta(days=1)
        ag.start_date = today - timedelta(days=2)
        ag.save()
        self.assertEqual(ranks.next_desks(self.staff), [(self.manager, None)])

    def test_acting_leader_covers_requests_already_waiting(self):
        req = self.create()
        today = timezone.localdate()
        ActingAssignment.objects.create(leader=self.manager, acting=self.outsider,
                                        start_date=today, end_date=today)
        self.as_(self.outsider)
        self.assertEqual(self.client.get(req.get_absolute_url()).status_code, 200)
        self.assertContains(self.client.get(reverse("request_inbox")), req.number)
        self.act(self.outsider, req, "forward", send_to=self.director.pk)
        req.refresh_from_db()
        self.assertEqual(req.holder, self.director)

    def test_acting_pages_and_permissions(self):
        today = timezone.localdate()
        url = reverse("acting_list")
        # Ordinary staff cannot open it or appoint.
        self.as_(self.staff)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.post(reverse("acting_add"), {"leader": self.manager.pk, "acting": self.staff.pk,
                                                 "start_date": today, "end_date": today})
        self.assertFalse(ActingAssignment.objects.exists())
        # A leader appoints their own stand-in, but nobody else's.
        self.as_(self.manager)
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self.client.post(reverse("acting_add"), {"leader": self.sales_head.pk, "acting": self.staff.pk,
                                                     "start_date": today, "end_date": today})
        self.assertIn("leader", r.context["form"].errors)
        r = self.client.post(reverse("acting_add"), {"leader": self.manager.pk, "acting": self.staff.pk,
                                                     "start_date": today, "end_date": today + timedelta(days=2),
                                                     "reason": "Annual leave"})
        self.assertRedirects(r, url)
        a = ActingAssignment.objects.get()
        self.assertEqual((a.leader, a.acting, a.created_by), (self.manager, self.staff, self.manager))
        self.assertTrue(Notification.objects.filter(recipient=self.staff).exists())
        # Overlaps and bad dates are refused.
        r = self.client.post(reverse("acting_add"), {"leader": self.manager.pk, "acting": self.outsider.pk,
                                                     "start_date": today, "end_date": today})
        self.assertTrue(r.context["form"].errors)
        r = self.client.post(reverse("acting_add"), {"leader": self.manager.pk, "acting": self.manager.pk,
                                                     "start_date": today, "end_date": today + timedelta(days=9)})
        self.assertTrue(r.context["form"].errors)
        # The acting person sees the page and the Ag. menu link.
        self.as_(self.staff)
        r = self.client.get(url)
        self.assertContains(r, "Annual leave")
        links = [c["url"] for g in r.context["nav_menu"] for c in g["children"]]
        self.assertIn("acting_list", links)
        # The leader is back: ending one that started today removes it outright.
        self.as_(self.manager)
        self.client.post(reverse("acting_end", args=[a.pk]))
        self.assertFalse(ActingAssignment.objects.exists())
        self.assertEqual(ranks.away_ids(), set())
        # One that already ran is cut short and kept in the history.
        old = ActingAssignment.objects.create(leader=self.manager, acting=self.staff,
                                              start_date=today - timedelta(days=2), end_date=today + timedelta(days=2))
        self.client.post(reverse("acting_end", args=[old.pk]))
        old.refresh_from_db()
        self.assertEqual(old.end_date, today - timedelta(days=1))
        self.assertContains(self.client.get(url), "Ended")
        # HR with "manage acting" may appoint for any leader.
        hr = Employee.objects.create_user("hr@corp.test", "x", first_name="Hana", last_name="T")
        hr.groups.add(make_role("HR", "employees.manage_acting"))
        self.as_(hr)
        r = self.client.post(reverse("acting_add"), {"leader": self.sales_head.pk, "acting": self.outsider.pk,
                                                     "start_date": today, "end_date": today})
        self.assertRedirects(r, url)


@override_settings(MEDIA_ROOT=MEDIA, PRIVATE_MEDIA_ROOT=PRIVATE)
class EditableRankTests(FlowBase):
    """The ladder comes from Settings -> Leadership ranks, so routing follows its edits."""

    def test_default_ranks_are_seeded(self):
        names = list(LeadershipRank.objects.values_list("name", flat=True))
        self.assertEqual(names, ["Staff", "Supervisor", "Head of department / Manager", "Director"])
        self.assertTrue(LeadershipRank.objects.get(name="Director").can_approve)
        self.assertTrue(LeadershipRank.objects.get(name__startswith="Head").for_department_heads)
        self.assertEqual(self.staff.rank_name, "Staff")  # no rank set = the lowest

    def test_a_new_rank_becomes_a_step(self):
        # Add "Deputy Director" between Head (30) and Director (40), company-wide.
        deputy_rank = LeadershipRank.objects.create(name="Deputy Director", level=35, scope="company")
        deputy = Employee.objects.create_user("dd@corp.test", "x", first_name="Dede", last_name="T", rank=deputy_rank)
        self.assertEqual([p.pk for p, _ in ranks.next_desks(self.manager)], [deputy.pk])  # no skipping it
        self.assertEqual([p.pk for p, _ in ranks.next_desks(deputy)], [self.director.pk])
        self.assertFalse(ranks.can_approve(deputy))
        # Switching on "Gives the final approval" lets its holders approve.
        deputy_rank.can_approve = True
        deputy_rank.save()
        self.assertTrue(ranks.can_approve(deputy))

    def test_department_scope_and_head_flag_follow_the_settings(self):
        head_rank = LeadershipRank.objects.get(name__startswith="Head")
        # Move the "department heads" flag to a new rank: Musa (rank Head, not a Department.head) still counts by rank.
        chief = LeadershipRank.objects.create(name="Chief", level=33, for_department_heads=True)
        head_rank.refresh_from_db()
        self.assertFalse(head_rank.for_department_heads)  # only one rank holds the flag
        # Salim heads Sales (Department.head) and now counts as "Chief" there.
        self.assertEqual([p.pk for p, _ in ranks.next_desks(self.outsider)], [self.sales_head.pk])
        self.assertIn((chief, self.sales.pk), ranks.own_capacities(self.sales_head))

    def test_no_approver_means_no_approval(self):
        LeadershipRank.objects.filter(name="Director").update(can_approve=False)
        self.director.refresh_from_db()
        self.assertFalse(ranks.can_approve(self.director))

    def test_settings_page_add_edit_delete(self):
        admin = Employee.objects.create_user("root@corp.test", "x", first_name="Root", last_name="T", is_superuser=True)
        self.as_(admin)
        r = self.client.get(reverse("rank_list"))
        self.assertContains(r, "Head of department / Manager")
        links = [c["url"] for g in r.context["nav_menu"] for c in g["children"]]
        self.assertIn("rank_list", links)
        # Add: name and level must be unique.
        r = self.client.post(reverse("rank_add"), {"name": "staff", "level": 40, "scope": "department", "color": "blue"})
        self.assertEqual(set(r.context["form"].errors), {"name", "level"})
        r = self.client.post(reverse("rank_add"), {"name": "Team Leader", "level": 15, "scope": "department",
                                                   "color": "teal", "description": "Leads a small team."})
        self.assertRedirects(r, reverse("rank_list"))
        tl = LeadershipRank.objects.get(name="Team Leader")
        # It shows on the employee form and the employee filter.
        page = self.client.get(reverse("employee_edit", args=[self.staff.pk])).content.decode()
        self.assertIn(f'value="{tl.pk}"', page)
        self.assertIn("Team Leader", self.client.get(reverse("employee_list")).content.decode())
        # The only approving rank cannot lose the power or be deleted.
        director = LeadershipRank.objects.get(name="Director")
        r = self.client.post(reverse("rank_edit", args=[director.pk]), {"name": "Director", "level": 40,
                                                                        "scope": "company", "color": "amber"})
        self.assertIn("can_approve", r.context["form"].errors)
        self.client.post(reverse("rank_delete", args=[director.pk]))
        self.assertTrue(LeadershipRank.objects.filter(pk=director.pk).exists())
        # Deleting a rank drops its holders to the lowest one.
        self.staff.rank = tl
        self.staff.save()
        self.client.post(reverse("rank_delete", args=[tl.pk]))
        self.staff.refresh_from_db()
        self.assertIsNone(self.staff.rank)
        self.assertEqual(self.staff.rank_name, "Staff")
        # The standard ranks can be restored.
        LeadershipRank.objects.filter(name="Supervisor").delete()
        self.client.post(reverse("rank_seed"))
        self.assertTrue(LeadershipRank.objects.filter(name="Supervisor").exists())

    def test_only_permitted_people_manage_ranks(self):
        self.as_(self.staff)
        self.assertEqual(self.client.get(reverse("rank_list")).status_code, 403)
        self.client.post(reverse("rank_add"), {"name": "X", "level": 99, "scope": "company", "color": "blue"})
        self.assertFalse(LeadershipRank.objects.filter(name="X").exists())
        # A rank on the employee form needs "assign roles": others never see or send it.
        hr = Employee.objects.create_user("hr2@corp.test", "x", first_name="Hawa", last_name="T")
        hr.groups.add(make_role("Editors", "employees.view_employee", "employees.change_employee"))
        self.as_(hr)
        self.assertNotIn('name="rank"', self.client.get(reverse("employee_edit", args=[self.staff.pk])).content.decode())


@override_settings(MEDIA_ROOT=MEDIA, SMS_BACKEND="locmem")
class FinalPaymentTests(FlowBase):
    """Director approves -> the accountant enters the details and completes it with the SMS code."""

    def prepared(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        self.act(self.accountant, req, "prepare", method="mobile", institution="M-Pesa", account_name="SARA T",
                 account_number="0754 111 222")
        req.refresh_from_db()
        self.assertEqual((req.status, req.pay_account_number), ("ready", "+255754111222"))
        return req

    def test_the_code_goes_to_the_accountant_straight_away(self):
        from core import sms
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        sms.outbox.clear()
        r = self.act(self.accountant, req, "prepare", method="cash", account_name="Sara", amount="999")
        self.assertRedirects(r, req.get_absolute_url() + "#act", fetch_redirect_response=False)
        self.assertEqual(len(sms.outbox), 1)
        page = self.client.get(req.get_absolute_url())
        self.assertTrue(page.context["code_sent"])
        self.assertNotContains(page, 'name="amount"')
        self.act(self.accountant, req, "release", code=sms.outbox[0]["text"][:6], amount="999")
        req.refresh_from_db()
        self.assertEqual((req.status, req.amount), ("paid", Decimal("250000")))  # as the director approved
        self.assertEqual(Expense.objects.get().amount, Decimal("250000"))

    def form_for(self, req):
        self.as_(self.accountant)
        return self.client.get(req.get_absolute_url()).context["prepare_form"]

    def approved(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        req.refresh_from_db()
        return req

    def test_the_account_comes_from_the_employees_profile_and_can_be_changed(self):
        Employee.objects.filter(pk=self.staff.pk).update(
            bank_name="CRDB Bank", bank_account_number="0150 99", mobile_money_network="M-Pesa",
            mobile_money_number="+255754111222")
        req = self.approved()
        form = self.form_for(req)
        self.assertEqual({k: form[k].value() for k in ("pay_to", "method", "institution", "account_name", "account_number")},
                         {"pay_to": "employee", "method": "bank", "institution": "CRDB Bank",
                          "account_name": "Sara T", "account_number": "0150 99"})
        self.assertIn("+255754111222", str(form["pay_to"]))  # for switching to mobile money
        # Another method and another account, for this payment only.
        self.act(self.accountant, req, "prepare", pay_to="other", method="mobile", institution="Airtel Money",
                 account_name="Office Mart", account_number="0784 000 111")
        req.refresh_from_db()
        self.assertEqual((req.payment_method, req.pay_account_name, req.pay_account_number),
                         ("mobile", "Office Mart", "+255784000111"))
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.bank_account_number, "0150 99")
        form = self.form_for(req)  # correcting shows what was entered, not the profile
        self.assertEqual((form["pay_to"].value(), form["account_number"].value()), ("other", "+255784000111"))

    def test_the_suppliers_account_on_the_request_reaches_the_accountant(self):
        supplier = {"pay_to": "supplier", "supplier_name": "Office Mart Ltd", "supplier_method": "lipa",
                    "supplier_institution": "M-Pesa", "supplier_account": "55 66 77"}
        req = self.create(**supplier)
        self.assertEqual((req.pay_to, req.payee, req.payee_line),
                         ("supplier", "Office Mart Ltd", "Lipa namba · M-Pesa · 556677"))
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.as_(self.director)  # seen before approving
        self.assertContains(self.client.get(req.get_absolute_url()), "Lipa namba · M-Pesa · 556677")
        self.assertContains(self.client.get(reverse("approvals")), "Lipa namba · M-Pesa · 556677")
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        form = self.form_for(req)
        data = {k: form[k].value() for k in ("pay_to", "method", "institution", "account_name", "account_number")}
        self.assertEqual(data, {"pay_to": "other", "method": "lipa", "institution": "M-Pesa",
                                "account_name": "Office Mart Ltd", "account_number": "556677"})
        self.act(self.accountant, req, "prepare", **data)
        self.act(self.accountant, req, "release")
        self.assertEqual(Expense.objects.get().payee, "Office Mart Ltd")

    def test_a_suppliers_account_must_be_complete(self):
        self.as_(self.staff)
        data = {"title": "T", "category": "supplies", "amount": "10", "purpose": "x", "send_to": self.manager.pk,
                "pay_to": "supplier", "supplier_method": "mobile"}
        r = self.client.post(reverse("request_new"), data)
        self.assertEqual(set(r.context["form"].errors), {"supplier_name", "supplier_institution", "supplier_account"})
        r = self.client.post(reverse("request_new"), {**data, "supplier_name": "A", "supplier_institution": "M-Pesa",
                                                      "supplier_method": "lipa", "supplier_account": "12ab"})
        self.assertEqual(set(r.context["form"].errors), {"supplier_account"})
        self.assertFalse(PaymentRequest.objects.exists())

    def test_mobile_money_when_there_is_no_bank_account_and_nothing_when_neither(self):
        req = self.approved()
        form = self.form_for(req)
        self.assertEqual((form["account_name"].value(), form["account_number"].value()), ("Sara T", None))
        self.assertIn("has no bank or mobile money account", form["pay_to"].help_text)
        Employee.objects.filter(pk=self.staff.pk).update(mobile_money_network="M-Pesa", mobile_money_number="+255754111222")
        form = self.form_for(req)
        self.assertEqual((form["method"].value(), form["account_number"].value()), ("mobile", "+255754111222"))

    def test_a_request_naming_a_supplier_is_not_filled_with_the_employees_account(self):
        Employee.objects.filter(pk=self.staff.pk).update(bank_name="CRDB Bank", bank_account_number="0150 99")
        req = self.approved()
        PaymentRequest.objects.filter(pk=req.pk).update(payee="Office Mart Ltd")
        form = self.form_for(req)
        self.assertEqual((form["pay_to"].value(), form["account_name"].value(), form["account_number"].value()),
                         ("other", "Office Mart Ltd", None))

    def test_an_accountant_pays_their_own_request_only_after_the_director_approves(self):
        details = {"method": "cash", "account_name": "Abdul T"}
        self.as_(self.accountant)  # nobody leads Finance, so it goes straight to the director
        self.client.post(reverse("request_new"), {"title": "Taxi", "category": "travel", "amount": "20000",
                                                  "purpose": "Bank visit", "send_to": self.director.pk})
        req = PaymentRequest.objects.get(requested_by=self.accountant)
        self.act(self.accountant, req, "approve", payer=self.accountant.pk)
        self.act(self.accountant, req, "prepare", **details)
        self.act(self.accountant, req, "release")
        req.refresh_from_db()
        self.assertEqual((req.status, req.holder), ("in_review", self.director))
        self.assertFalse(Expense.objects.exists())
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        self.act(self.accountant, req, "prepare", **details)
        self.act(self.accountant, req, "release")
        req.refresh_from_db()
        self.assertEqual((req.status, req.approved_by, req.paid_by), ("paid", self.director, self.accountant))

    def test_payments_prepared_before_the_change_can_be_completed(self):
        req = self.prepared()
        PaymentRequest.objects.filter(pk=req.pk).update(holder=self.director)  # as it used to be
        req.steps.filter(action="prepared").update(to_user=self.director)
        self.as_(self.accountant)
        self.assertEqual(self.client.get(reverse("payment_queue")).context["ready"], [req])
        self.act(self.accountant, req, "release")
        req.refresh_from_db()
        self.assertEqual((req.status, req.paid_by), ("paid", self.accountant))

    def test_approval_needs_no_code(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        req.refresh_from_db()
        self.assertEqual((req.status, req.holder), ("approved", self.accountant))

    def test_prepare_needs_an_account(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        r = self.act(self.accountant, req, "prepare", method="bank", account_name="X")
        self.assertContains(r, "Enter the account or phone number.")
        req.refresh_from_db()
        self.assertEqual(req.status, "approved")

    def test_no_code_or_wrong_code_does_not_pay(self):
        from core import sms
        from core.models import ApprovalToken
        req = self.prepared()
        ApprovalToken.objects.all().delete()
        self.act(self.accountant, req, "release", code="123456")  # no code sent yet
        req.refresh_from_db()
        self.assertEqual(req.status, "ready")
        sms.outbox.clear()
        self.client.post(reverse("request_code", args=[req.pk]))
        code = sms.outbox[-1]["text"][:6]
        self.assertIn(req.number, sms.outbox[-1]["text"])
        self.act(self.accountant, req, "release", code="000000" if code != "000000" else "111111")
        req.refresh_from_db()
        self.assertEqual(req.status, "ready")
        self.assertFalse(Expense.objects.exists())
        self.act(self.accountant, req, "release", code=code)
        req.refresh_from_db()
        self.assertEqual(req.status, "paid")
        self.assertEqual(Expense.objects.get().notes.split(" · ")[0], f"Mobile money M-Pesa +255754111222 {req.payment_reference}")

    def test_code_problems_are_shown(self):
        """No code, wrong code and expired code each say so on the request page."""
        from core import sms
        from core.models import ApprovalToken
        req = self.prepared()
        ApprovalToken.objects.all().delete()
        r = self.act(self.accountant, req, "release", code="123456")
        self.assertContains(r, "Send yourself a payment code first")
        sms.outbox.clear()
        self.client.post(reverse("request_code", args=[req.pk]))
        code = sms.outbox[-1]["text"][:6]
        wrong = "000000" if code != "000000" else "111111"
        r = self.act(self.accountant, req, "release", code=wrong)
        self.assertContains(r, "Wrong code. 4 tries left.")
        ApprovalToken.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        r = self.act(self.accountant, req, "release", code=code)
        self.assertContains(r, "The code has expired")
        req.refresh_from_db()
        self.assertEqual(req.status, "ready")

    def paid(self, receipt):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.act(self.director, req, "approve", payer=self.accountant.pk)
        data = {"method": "mobile", "institution": "M-Pesa", "account_name": "SARA T", "account_number": "0754 111 222"}
        if receipt:
            data["receipt_required"] = "on"
        self.act(self.accountant, req, "prepare", **data)
        self.act(self.accountant, req, "release")
        req.refresh_from_db()
        self.assertEqual((req.status, req.receipt_required), ("paid", receipt))
        return req

    def menu_alert(self, user):
        from core.navigation import build_menu
        self.as_(user)
        request = self.client.get(reverse("request_list")).wsgi_request
        return next(g for g in build_menu(request) if g["key"] == "requests")["alert"]

    def test_receipt_asked_after_payment(self):
        req = self.paid(receipt=True)
        asked = Notification.objects.filter(recipient=self.staff, text__startswith="Upload the receipt")
        self.assertEqual(asked.count(), 1)
        self.assertTrue(asked.get().url.endswith("#receipt"))
        self.assertTrue(req.receipt_missing)
        self.assertEqual(self.menu_alert(self.staff), 1)  # red number in the sidebar
        self.assertIsNone(self.menu_alert(self.manager))
        self.as_(self.staff)
        r = self.client.get(reverse("request_list"))
        self.assertContains(r, "1 receipt to upload.")
        self.assertEqual([x.pk for x in self.client.get(reverse("request_receipts")).context["rows"]], [req.pk])
        self.assertContains(self.client.get(req.get_absolute_url()), "Paid — upload the receipt.")

        # Someone else cannot upload it; the requester can.
        self.as_(self.manager)
        self.client.post(reverse("request_act", args=[req.pk, "receipt"]),
                         {"receipt": SimpleUploadedFile("r.pdf", b"%PDF-1.4", "application/pdf")})
        req.refresh_from_db()
        self.assertTrue(req.receipt_missing)
        self.as_(self.staff)
        r = self.client.post(reverse("request_act", args=[req.pk, "receipt"]),
                             {"receipt": SimpleUploadedFile("receipt.pdf", b"%PDF-1.4 receipt", "application/pdf"),
                              "note": "Toner receipt"})
        self.assertRedirects(r, req.get_absolute_url())
        req.refresh_from_db()
        self.assertFalse(req.receipt_missing)
        self.assertTrue(req.steps.filter(action="receipt", attachment__endswith=".pdf").exists())
        self.assertIsNone(self.menu_alert(self.staff))
        self.assertTrue(Notification.objects.filter(recipient=self.accountant, text__contains="uploaded the receipt")
                        .exists())

        # The receipt is also kept in the payment receipts folder of the library.
        from documents import services as docs
        from documents.models import Document
        doc = Document.objects.get(payment_request=req)
        self.assertEqual(doc.folder, docs.receipts_folder())
        self.assertEqual(doc.folder.name, "Payment receipts")
        self.assertEqual((doc.category, doc.confidentiality, doc.uploaded_by),
                         ("finance", "confidential", self.staff))
        self.assertEqual(doc.number, f"{req.number}-RCT")
        self.assertTrue(doc.file.storage.exists(doc.file.name))
        self.assertTrue(doc.title.startswith(f"Receipt · {req.number}"))
        self.assertTrue(docs.can_open(self.staff, doc) and docs.can_open(self.accountant, doc))
        self.assertFalse(docs.can_open(self.outsider, doc))
        self.assertContains(self.client.get(doc.folder.get_absolute_url()), "Receipt")

    def test_no_receipt_asked_when_not_ticked(self):
        req = self.paid(receipt=False)
        self.assertFalse(Notification.objects.filter(text__startswith="Upload the receipt").exists())
        self.assertFalse(req.receipt_missing)
        self.assertIsNone(self.menu_alert(self.staff))
        self.assertNotContains(self.client.get(reverse("request_list")), "Receipts to upload")
        self.client.post(reverse("request_act", args=[req.pk, "receipt"]),
                         {"receipt": SimpleUploadedFile("r.pdf", b"%PDF-1.4", "application/pdf")})
        self.assertFalse(req.steps.filter(action="receipt").exists())

    def test_only_payment_officers_get_a_code(self):
        from core import sms
        req = self.prepared()
        sms.outbox.clear()
        for person in (self.manager, self.director, self.staff):
            self.as_(person)
            self.client.post(reverse("request_code", args=[req.pk]))
        self.assertEqual(sms.outbox, [])

    def test_correcting_the_details_needs_a_new_code(self):
        from core import sms
        sms.outbox.clear()
        req = self.prepared()
        old = sms.outbox[-1]["text"][:6]
        self.act(self.accountant, req, "prepare", method="mobile", institution="M-Pesa", account_name="SARA T",
                 account_number="0754 999 000")
        req.refresh_from_db()
        self.assertEqual((req.status, req.pay_account_number), ("ready", "+255754999000"))
        new = sms.outbox[-1]["text"][:6]
        if old != new:
            self.act(self.accountant, req, "release", code=old)
            req.refresh_from_db()
            self.assertEqual(req.status, "ready")
        self.act(self.accountant, req, "release", code=new)
        req.refresh_from_db()
        self.assertEqual(req.status, "paid")

    def test_approve_from_the_approvals_page_and_the_accountant_pays(self):
        req = self.create()
        self.act(self.manager, req, "forward", send_to=self.director.pk)
        self.as_(self.director)
        page = self.client.get(reverse("approvals"))
        self.assertEqual(page.context["requests"], [req])
        nxt = reverse("approvals") + "?tab=new"
        r = self.act(self.director, req, "approve", payer=self.accountant.pk, next=nxt)
        self.assertRedirects(r, nxt, fetch_redirect_response=False)
        self.act(self.accountant, req, "prepare", method="bank", institution="NMB Bank", account_name="OFFICE MART",
                 account_number="2011")
        self.as_(self.director)
        page = self.client.get(reverse("approvals"))
        self.assertEqual(page.context["requests"], [])
        self.assertIsNone(next(g for g in page.context["nav_menu"] if g["key"] == "approvals")["badge"])
        self.act(self.accountant, req, "release")
        self.as_(self.director)
        req.refresh_from_db()
        self.assertEqual(req.status, "paid")
        approved = self.client.get(reverse("approvals"), {"tab": "approved"}).context["approved"]
        self.assertEqual([(r["title"], r["sub"].split(" · ")[1]) for r in approved],
                         [(req.title, "paid & recorded in expenses")])


class PaymentReferenceTests(FlowBase):
    """PAY-2026-0012 for DKZ-2026-0012: made by the system, one per request."""

    def make(self, **extra):
        return PaymentRequest.objects.create(requested_by=self.staff, title="Paper", purpose="x", payee="Shop",
                                             category="supplies", amount=Decimal("1000"), currency="TZS", **extra)

    def test_each_payment_has_its_own(self):
        from . import services
        reqs = [services.prepare(self.make(status="approved", holder=self.accountant), self.accountant, "cash", "", "Shop", "")
                for _ in range(2)]
        self.assertEqual([r.payment_reference for r in reqs],
                         [f"PAY-{timezone.localdate():%Y}-{r.pk:04d}" for r in reqs])
        self.assertNotEqual(reqs[0].payment_reference, reqs[1].payment_reference)

    def test_older_ones_get_it_when_paid_and_typed_ones_stay(self):
        from . import services
        for typed in ("", "INV-77"):
            req = self.make(status="ready", holder=self.accountant, payment_method="cash", payment_reference=typed,
                            prepared_by=self.accountant)
            req.refresh_from_db()
            with override_settings(PAYMENT_OTP=False):
                services.release(req, self.accountant, services.fingerprint(req))
            req.refresh_from_db()
            wanted = typed or f"PAY-{timezone.localdate():%Y}-{req.pk:04d}"
            self.assertEqual((req.status, req.payment_reference), ("paid", wanted))
            self.assertIn(wanted, Expense.objects.get(payment_request=req).notes)
