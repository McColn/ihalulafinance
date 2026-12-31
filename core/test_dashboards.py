from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.models import Notification
from employees.models import ActingAssignment, Department, Employee
from leaves.models import LeaveRequest, LeaveType
from payments.models import PaymentRequest

DIRECTOR = ("employees.view_employee", "payments.view_all_requests", "payroll.view_payroll", "finance.view_income",
            "finance.view_expense", "accounting.view_company_report")
ACCOUNTANT = ("payments.process_payment", "payroll.view_payroll", "finance.view_income", "finance.view_expense",
              "accounting.view_company_report")


class DashboardKindsTests(TestCase):
    """Directors see the company, accountants the money, heads their people, others themselves."""

    def setUp(self):
        self.today = timezone.localdate()
        self.ops = Department.objects.create(name="Operations")
        self.sales = Department.objects.create(name="Sales")
        self.head = self.person("Hawa", self.ops)
        self.ops.head = self.head
        self.ops.save()
        self.juma = self.person("Juma", self.ops)
        self.gone = self.person("Gaspar", self.ops, is_active=False)
        self.neema = self.person("Neema", self.sales)

    def person(self, name, department=None, keys=(), **extra):
        user = Employee.objects.create_user(f"{name}@corp.test".lower(), "x", first_name=name, last_name="Test",
                                            department=department, **extra)
        if keys:
            self.allow(user, *keys)
        return user

    def allow(self, user, *keys):
        perms = catalog_permissions()
        role = Role.objects.create(name=f"Role {user.pk} {len(keys)}")
        role.permissions.set([perms[k] for k in keys])
        user.groups.add(role)

    def open(self, user):
        self.client.force_login(user)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        return r

    def sections(self, user):
        context = self.open(user).context
        return {k for k in ("people", "team", "personal", "cash", "payroll", "requests", "documents") if k in context}

    def ask(self, user, status, title="Paper"):
        return PaymentRequest.objects.create(requested_by=user, title=title, purpose="x", payee="Shop",
                                             category="supplies", amount=D("1000"), currency="TZS", status=status)

    def leave(self, user, start, end, status="approved"):
        kind = LeaveType.objects.first() or LeaveType.objects.create(name="Annual", days_per_year=28)
        return LeaveRequest.objects.create(employee=user, leave_type=kind, requested_type=kind, start_date=start,
                                           end_date=end, days=1, status=status)

    def test_who_sees_what(self):
        company = {"people", "cash", "payroll", "requests", "documents"}
        self.assertEqual(self.sections(self.person("Dora", keys=DIRECTOR)), company)
        self.assertEqual(self.sections(self.person("Asha", keys=ACCOUNTANT)), {"cash", "payroll", "requests"})
        self.assertEqual(self.sections(self.head), {"team"})
        self.assertEqual(self.sections(self.neema), {"personal"})

    def test_seeing_the_employee_list_is_not_seeing_the_company(self):
        self.allow(self.neema, "employees.view_employee", "employees.view_department")
        self.allow(self.head, "employees.view_employee", "employees.change_employee")
        self.assertEqual(self.sections(self.neema), {"personal"})
        self.assertEqual(self.sections(self.head), {"team"})

    def test_an_accountant_who_heads_a_department_has_both(self):
        self.allow(self.head, *ACCOUNTANT, "employees.view_employee")
        self.assertEqual(self.sections(self.head), {"team", "cash", "payroll", "requests"})

    def test_a_director_who_heads_a_department_sees_the_company(self):
        self.allow(self.head, *DIRECTOR)
        self.assertNotIn("team", self.sections(self.head))

    def test_every_kind_has_waiting_for_you_once(self):
        for user in (self.person("Dora", keys=DIRECTOR), self.person("Asha", keys=ACCOUNTANT), self.head, self.neema,
                     self.person("Pili", keys=("payroll.view_payroll",))):
            self.assertContains(self.open(user), "Waiting for you", 1)
        self.allow(self.head, *ACCOUNTANT)
        self.assertContains(self.open(self.head), "Waiting for you", 1)

    def test_head_sees_only_their_department(self):
        self.leave(self.juma, self.today, self.today + timedelta(days=2))
        self.leave(self.juma, self.today + timedelta(days=9), self.today + timedelta(days=10))
        self.leave(self.neema, self.today, self.today)
        Employee.objects.filter(pk__in=[self.juma.pk, self.neema.pk]).update(contract_end=self.today + timedelta(days=5))
        r = self.open(self.head)
        self.assertEqual([s["value"] for s in r.context["team"]["stats"]], [3, 2, 1, 1])
        self.assertContains(r, "Juma Test")
        self.assertContains(r, "Gaspar Test")
        self.assertNotContains(r, "Neema Test")
        self.assertNotContains(r, reverse("employee_list") + "?")  # no right to open that list

    def test_head_cards_open_a_list_with_the_same_number(self):
        self.allow(self.head, "employees.view_employee")
        Employee.objects.filter(pk=self.juma.pk).update(contract_end=self.today + timedelta(days=5))
        for s in self.open(self.head).context["team"]["stats"]:
            if s["url"]:
                self.assertEqual(self.client.get(s["url"]).context["page"].paginator.count, s["value"], s["label"])

    def test_acting_head_sees_the_department_only_while_acting(self):
        acting = ActingAssignment.objects.create(leader=self.head, acting=self.neema, start_date=self.today, end_date=self.today)
        self.assertEqual(self.sections(self.neema), {"team"})
        acting.start_date = acting.end_date = self.today - timedelta(days=1)
        acting.save()
        self.assertEqual(self.sections(self.neema), {"personal"})

    def test_personal_numbers_are_their_own(self):
        S = PaymentRequest.Status
        for status in (S.IN_REVIEW, S.APPROVED, S.PAID, S.PAID, S.CANCELLED):
            self.ask(self.neema, status, "Neema paper")
        self.ask(self.juma, S.PAID, "Juma secret")
        Notification.objects.create(recipient=self.neema, text="For Neema")
        Notification.objects.create(recipient=self.neema, text="Old one", read_at=timezone.now())
        Notification.objects.create(recipient=self.juma, text="For Juma")
        self.leave(self.neema, self.today + timedelta(days=3), self.today + timedelta(days=4))
        r = self.open(self.neema)
        stats = r.context["personal"]["stats"]
        self.assertEqual([s["value"] for s in stats], [1, 5, 3, 1])
        self.assertEqual([s["note"] for s in stats][1:3], ["1 under review", "2 already paid"])
        self.assertContains(r, "Neema!")
        self.assertContains(r, "Your next leave:")
        self.assertContains(r, "For Neema")
        self.assertNotContains(r, "For Juma")
        self.assertNotContains(r, "Juma secret")
        for s in stats:
            self.assertEqual(self.client.get(s["url"]).status_code, 200)

    def test_new_person_with_nothing_yet_and_in_swahili(self):
        LeaveType.objects.all().delete()
        self.neema.language = "sw"
        self.neema.save()
        self.assertContains(self.open(self.neema), "Karibu tena")
