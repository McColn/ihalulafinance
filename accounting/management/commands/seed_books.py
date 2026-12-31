"""
python manage.py seed_books [--reset]

Demo books: opening balances on the day before the first money record (bank, cash, mobile
money, owners' capital and a bank loan), plus a few typical journal entries — a loan
repayment, monthly bank charges, an unpaid utility bill and an invoice a customer has not
paid yet — so the balance sheet has something in every section. Entries are marked with
the reference DEMO; --reset deletes them first. Do not run it on a production database.
"""
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounting.models import Account, JournalEntry, JournalLine
from employees.models import Employee

D = Decimal


class Command(BaseCommand):
    help = "Create demo opening balances and journal entries."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete the demo entries first.")

    @transaction.atomic
    def handle(self, *args, **opts):
        if opts["reset"]:
            JournalEntry.objects.filter(reference="DEMO").delete()
        if JournalEntry.objects.filter(reference="DEMO").exists():
            self.stdout.write("Demo books already there; use --reset to make them again.")
            return
        if JournalEntry.objects.filter(kind=JournalEntry.Kind.OPENING).exists():
            self.stdout.write("Opening balances were entered by hand; they are left alone.")
            opening = False
        else:
            opening = True
        from finance.models import Expense, Income
        firsts = [d for d in (Income.objects.order_by("date").values_list("date", flat=True).first(),
                              Expense.objects.order_by("date").values_list("date", flat=True).first()) if d]
        today = timezone.localdate()
        start = (min(firsts) if firsts else today.replace(month=1, day=1)) - timedelta(days=1)
        a = {x.code: x for x in Account.objects.all()}
        user = Employee.objects.filter(is_superuser=True).first()
        made = 0

        def entry(day, description, lines, kind=JournalEntry.Kind.GENERAL):
            nonlocal made
            assert sum(l[1] for l in lines) == sum(l[2] for l in lines), description
            e = JournalEntry.objects.create(date=day, kind=kind, description=description, reference="DEMO",
                                            created_by=user)
            for code, dr, cr, memo in [(*l, "")[:4] for l in lines]:
                JournalLine.objects.create(entry=e, account=a[code], debit=dr, credit=cr, memo=memo)
            made += 1

        if opening:
            entry(start, "Opening balances", [
                ("1010", D("900000000"), D(0), "CRDB current account"),
                ("1000", D("5000000"), D(0), "Petty cash"),
                ("1020", D("10000000"), D(0), "M-Pesa till"),
                ("3000", D(0), D("700000000"), "Owners' capital"),
                ("2500", D(0), D("215000000"), "NMB business loan"),
            ], kind=JournalEntry.Kind.OPENING)
        month = start + timedelta(days=1)
        while month <= today:
            end = (month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            if end <= today:
                entry(end, f"Bank charges {end:%B %Y}", [("5170", D("185000"), D(0)), ("1010", D(0), D("185000"))])
                if end.month % 3 == 0:
                    entry(end, f"Loan repayment {end:%B %Y}", [("2500", D("18000000"), D(0), "Principal"),
                                                               ("1010", D(0), D("18000000"), "NMB")])
            month = end + timedelta(days=1)
        entry(today - timedelta(days=5), "TANESCO bill for the month, not yet paid",
              [("5130", D("1450000"), D(0)), ("2000", D(0), D("1450000"), "TANESCO")])
        entry(today - timedelta(days=12), "Invoice INV-104 to a client, not yet paid",
              [("1100", D("12500000"), D(0), "Client"), ("4010", D(0), D("12500000"), "Consulting")])
        self.stdout.write(self.style.SUCCESS(f"{made} demo journal entries (opening balances on {start:%d %b %Y})."))
