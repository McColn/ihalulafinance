"""
Fill an empty database with sample departments, roles and employees.

    python manage.py seed_demo            # adds ~48 employees
    python manage.py seed_demo --count 120

Every sample employee gets the password "Demo@12345". Do not run this on a
production database.
"""
import random
from datetime import date, timedelta

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Role
from accounts.permissions import catalog_permissions
from employees.models import Department, Employee, LeadershipRank
from employees.rank_defaults import seed as seed_ranks

DEPARTMENTS = [
    ("Human Resources", "HR", "rose", "Hiring, onboarding, people operations and welfare."),
    ("Finance", "FIN", "green", "Budgets, payroll, accounting and reporting."),
    ("Engineering", "ENG", "indigo", "Builds and runs the company's products and internal tools."),
    ("Sales", "SAL", "amber", "Finds new customers and grows existing accounts."),
    ("Marketing", "MKT", "violet", "Brand, campaigns, content and market research."),
    ("Operations", "OPS", "teal", "Logistics, procurement and day-to-day running of the office."),
    ("Customer Support", "CS", "blue", "Helps customers by phone, email and chat."),
]

ROLES = {
    "HR Manager": ["employees.view_employee", "employees.add_employee", "employees.change_employee",
                   "employees.delete_employee", "employees.export_employee", "employees.manage_access",
                   "employees.view_department", "employees.add_department", "employees.change_department",
                   "employees.view_salary", "employees.change_salary", "accounts.view_role",
                   "payroll.view_payroll", "payroll.add_payroll", "finance.view_expense",
                   "finance.view_income", "leaves.view_all_leaves", "leaves.manage_leaves",
                   "leaves.manage_leave_settings"],
    "Department Lead": ["employees.view_employee", "employees.change_employee", "employees.export_employee",
                        "employees.view_department"],
    "Viewer": ["employees.view_employee", "employees.view_department"],
    "Director": ["employees.view_employee", "employees.view_department", "payroll.view_payroll",
                 "payroll.approve_payroll", "payroll.disburse_payroll", "payments.view_all_requests",
                 "finance.view_expense", "finance.view_income", "assets.view_asset", "leaves.view_all_leaves",
                 "accounting.view_financial_reports", "accounting.view_company_report", "budgets.view_budget",
                 "budgets.manage_budget"],
    "Accountant": ["payroll.view_payroll", "payments.process_payment", "finance.view_expense",
                   "finance.view_income", "finance.add_income", "finance.change_income", "finance.delete_income",
                   "documents.manage_library", "documents.approve_access", "assets.view_asset", "assets.add_asset", "assets.change_asset",
                   "assets.delete_asset", "assets.manage_asset_categories", "accounting.view_financial_reports",
                   "accounting.view_company_report", "accounting.manage_books", "budgets.view_budget",
                   "budgets.manage_budget", "budgets.adjust_budget"],
}
for _keys in ROLES.values():  # every demo role may chat
    _keys += ["chat.use_chat", "chat.create_group", "chat.send_voice", "chat.send_file", "chat.delete_message"]

FIRST = ["Amina", "Baraka", "Neema", "Juma", "Grace", "Daniel", "Rehema", "Joseph", "Fatma", "Emmanuel",
         "Upendo", "Hassan", "Sarah", "Peter", "Zawadi", "David", "Halima", "John", "Mary", "Said",
         "Esther", "Ali", "Lucy", "Michael", "Asha", "Kelvin", "Mwanaisha", "Brian", "Irene", "Omari"]
LAST = ["Mushi", "Mwakyusa", "Kimaro", "Hassan", "Njau", "Massawe", "Mollel", "Mbwambo", "Ndege", "Shirima",
        "Lyimo", "Ally", "Temba", "Mrema", "Swai", "Kweka", "Minja", "Mfinanga", "Laizer", "Kisanga"]
TITLES = {
    "HR": ["HR Officer", "Recruiter", "HR Assistant"],
    "FIN": ["Accountant", "Finance Officer", "Payroll Specialist"],
    "ENG": ["Software Engineer", "QA Engineer", "DevOps Engineer", "Product Designer"],
    "SAL": ["Sales Executive", "Account Manager", "Sales Associate"],
    "MKT": ["Marketing Officer", "Content Writer", "Graphic Designer"],
    "OPS": ["Operations Officer", "Procurement Officer", "Office Administrator"],
    "CS": ["Support Agent", "Customer Success Officer"],
}
PASSWORD = "Demo@12345"


def demo_contract(rng, employment_type, joined, today):
    """Fixed-term dates for non-permanent staff: a mix of running, expiring and expired."""
    if employment_type == "full_time" and rng.random() < 0.7:
        return joined, None  # permanent
    end = today + timedelta(days=rng.choice([rng.randint(-120, -1), rng.randint(0, 30), rng.randint(31, 600)]))
    months = rng.choice([6, 12, 24, 36])
    start = max(joined, end - timedelta(days=months * 30))
    return start, end


class Command(BaseCommand):
    help = "Add sample departments, roles and employees (for trying the system)."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=48)

    @transaction.atomic
    def handle(self, *args, count, **options):
        if Employee.objects.filter(email__endswith="@example.com").exists():
            raise CommandError("Sample data is already there (employees with @example.com emails).")
        rng = random.Random(7)

        perms = catalog_permissions()
        for name, keys in ROLES.items():
            role, _ = Role.objects.get_or_create(name=name)
            role.permissions.set([perms[k] for k in keys if k in perms])
        roles = {r.name: r for r in Role.objects.filter(name__in=ROLES)}

        seed_ranks(LeadershipRank)
        ranks = list(LeadershipRank.objects.order_by("level"))
        head_rank = next((r for r in ranks if r.for_department_heads), None)
        director_rank = next((r for r in reversed(ranks) if r.can_approve), None)
        supervisor_rank = next((r for r in ranks if r.name == "Supervisor"), None)

        departments = []
        for name, code, color, description in DEPARTMENTS:
            dept, _ = Department.objects.get_or_create(
                name=name, defaults={"code": code, "color": color, "description": description})
            departments.append(dept)

        hashed = make_password(PASSWORD)

        today = date.today()
        used_phones = set(Employee.objects.exclude(phone=None).values_list("phone", flat=True))
        created = []
        pay_rng = random.Random(77)  # its own generator: the rest of the demo data stays the same
        for i in range(count):
            first, last = rng.choice(FIRST), rng.choice(LAST)
            dept = departments[i % len(departments)]
            while True:
                phone = f"+2557{rng.randint(10, 99)}{rng.randint(100000, 999999)}"
                if phone not in used_phones:
                    used_phones.add(phone)
                    break
            joined = today - timedelta(days=rng.randint(0, 8 * 365))
            employment_type = rng.choices(["full_time", "part_time", "contract", "intern"], [70, 10, 14, 6])[0]
            contract_start, contract_end = demo_contract(rng, employment_type, joined, today)
            employee = Employee(
                first_name=first, last_name=last,
                email=f"{first}.{last}.{i + 1}@example.com".lower(),
                phone=phone,
                gender=rng.choice(["male", "female"]),
                date_of_birth=today - timedelta(days=rng.randint(22 * 365, 58 * 365)),
                department=dept,
                job_title=rng.choice(TITLES[dept.code]),
                employment_type=employment_type,
                date_joined=joined,
                contract_start=contract_start,
                contract_end=contract_end,
                gross_salary=rng.randrange(450_000, 6_000_000, 50_000),
                deduct_heslb=rng.random() < 0.3,
                is_active=rng.random() > 0.15,
                address=f"P.O. Box {rng.randint(100, 9999)}, Dar es Salaam",
                password=hashed,
                **demo_pay_account(pay_rng, first, last, phone),
            )
            employee.save()
            created.append(employee)

        # One head per department, who the others report to.
        for dept in departments:
            team = [e for e in created if e.department_id == dept.pk]
            if not team:
                continue
            head = team[0]
            head.job_title = f"Head of {dept.name}"
            head.is_active = True
            head.rank = head_rank
            head.save()
            head.groups.add(roles["HR Manager"] if dept.code == "HR" else roles["Department Lead"])
            dept.head = head
            dept.save()
            Employee.objects.filter(pk__in=[e.pk for e in team[1:]]).update(manager=head)
            if supervisor_rank and len(team) > 3:
                Employee.objects.filter(pk=team[1].pk).update(rank=supervisor_rank, is_active=True,
                                                              job_title=f"{dept.name} Supervisor")
        # A director at the top of the ladder, who gives the final approval.
        if director_rank and created:
            ops = next((d for d in departments if d.code == "OPS"), departments[-1])
            director = [e for e in created if e.department_id == ops.pk][-1]
            Employee.objects.filter(pk=director.pk).update(rank=director_rank, is_active=True, manager=None,
                                                           job_title="Managing Director")
            director.groups.add(roles["Director"])
            Employee.objects.filter(departments_led__isnull=False).update(manager=director)
        for e in rng.sample(created, k=min(8, len(created))):
            if not e.groups.exists():
                e.groups.add(roles["Viewer"])

        self.stdout.write(self.style.SUCCESS(
            f"Added {len(created)} employees, {len(departments)} departments and {len(roles)} roles. "
            f"Sample employees sign in with password {PASSWORD}."))


def demo_pay_account(rng, first, last, phone):
    """Most demo employees are paid into a bank account, some by mobile money, a few have nothing yet."""
    from employees.models import BANKS, MOBILE_NETWORKS
    roll = rng.random()
    if roll < 0.75:
        return {"bank_name": rng.choice(BANKS[:6]), "bank_branch": rng.choice(["Kariakoo", "Posta", "Mlimani City", "Arusha"]),
                "bank_account_name": f"{first} {last}".upper(),
                "bank_account_number": "".join(str(rng.randint(0, 9)) for _ in range(13))}
    if roll < 0.9:
        return {"mobile_money_network": rng.choice(MOBILE_NETWORKS[:3]), "mobile_money_number": phone}
    return {}
