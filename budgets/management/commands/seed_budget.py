"""
Demo budget: the current budget period (dates from the company settings), items for
every department sized from what each really spends, the period's payment requests
charged to their items, and a few fund additions.

    python manage.py seed_budget           # once
    python manage.py seed_budget --reset   # remove the demo period and make it again
"""
from decimal import ROUND_UP, Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum

from budgets.models import BudgetAdjustment, BudgetLine, BudgetPeriod, suggested_period
from core.models import CompanySettings
from employees.models import Department, Employee
from payments.models import PaymentRequest

DEMO_NOTE = "Demo budget (seed_budget)."
# Items every department gets, with a starting amount when it has spent nothing on them yet.
BASE_ITEMS = [
    ("Office supplies", "supplies", Decimal("2500000")),
    ("Staff travel & allowances", "travel", Decimal("6000000")),
    ("Repairs & maintenance", "maintenance", Decimal("3000000")),
    ("Professional services", "services", Decimal("5000000")),
]
EXTRA_ITEMS = [
    ("Utilities", "utilities", Decimal("4000000")),
    ("Equipment", "equipment", Decimal("8000000")),
    ("Other costs", "other", Decimal("1500000")),
]


def round_up(amount, step=Decimal("500000")):
    return (amount / step).quantize(Decimal("1"), rounding=ROUND_UP) * step


class Command(BaseCommand):
    help = "Create a demo budget for the current budget period and charge its requests to it."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Remove the demo period first.")

    @transaction.atomic
    def handle(self, *args, reset=False, **options):
        company = CompanySettings.load()
        start, end, name = suggested_period(company)
        if reset:
            demo = BudgetPeriod.objects.filter(notes=DEMO_NOTE).first()
            if demo:
                PaymentRequest.objects.filter(budget_line__period=demo).update(budget_line=None)
                demo.delete()
                self.stdout.write("Removed the demo budget.")
        if BudgetPeriod.objects.filter(start_date__lte=end, end_date__gte=start).exists():
            self.stdout.write(self.style.WARNING(f"A budget period already covers {name}; nothing to do "
                                                 "(use --reset to recreate the demo one)."))
            return
        admin = Employee.objects.filter(is_superuser=True).first()
        period = BudgetPeriod.objects.create(name=name, start_date=start, end_date=end, notes=DEMO_NOTE,
                                             created_by=admin)
        requests = PaymentRequest.objects.filter(created_at__date__gte=start, created_at__date__lte=end,
                                                 budget_line__isnull=True,
                                                 requested_by__department__isnull=False)
        spend = {}
        for row in (requests.exclude(status=PaymentRequest.Status.CANCELLED)
                    .values("requested_by__department", "category").annotate(t=Sum("amount"))):
            spend[(row["requested_by__department"], row["category"])] = row["t"]

        lines = {}
        for dept in Department.objects.all():
            items = list(BASE_ITEMS) + [i for i in EXTRA_ITEMS if (dept.pk, i[1]) in spend]
            for item_name, category, default in items:
                spent = spend.get((dept.pk, category), Decimal("0"))
                # Plan a bit more than is spent, so most items have room and a few run low.
                planned = max(default, round_up(spent * Decimal("1.25"))) if spent else default
                lines[(dept.pk, category)] = BudgetLine.objects.create(
                    period=period, department=dept, name=item_name, category=category, planned=planned)
        charged = 0
        for req in requests.select_related("requested_by"):
            line = lines.get((req.requested_by.department_id, req.category))
            if line:
                PaymentRequest.objects.filter(pk=req.pk).update(budget_line=line)
                charged += 1
        # One item planned too tight, then topped up; another reduced.
        tight = BudgetLine.objects.filter(period=period, category="travel").order_by("pk").first()
        if tight:
            BudgetAdjustment.objects.create(line=tight, amount=Decimal("2000000"), created_by=admin,
                                            reason="Extra field visits for the regional launch, approved by the "
                                                   "Director.")
        cut = BudgetLine.objects.filter(period=period, category="maintenance").order_by("-pk").first()
        if cut:
            BudgetAdjustment.objects.create(line=cut, amount=Decimal("-500000"), created_by=admin,
                                            reason="Moved to the equipment budget after the mid-year review.")
        self.stdout.write(self.style.SUCCESS(
            f"Budget {period}: {len(lines)} items for {Department.objects.count()} departments; "
            f"{charged} payment requests charged to them."))
