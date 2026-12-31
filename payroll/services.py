"""
Making a payroll: who is paid, what each person gets, and the expense records
it leaves behind.
"""
from collections import OrderedDict
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from employees.models import Employee
from employees.payroll import SalaryBreakdown, money
from finance.models import Expense

from .models import Payroll, PayrollAction, PayrollEntry

ZERO = Decimal("0.00")

# The expense records a payroll leaves, in order: (entry field, category, source, title, paid to).
# Other deductions follow, one record per deduction name.
EXPENSE_PLAN = [
    ("net", Expense.Category.SALARIES, Expense.Source.NET_PAY, "Net salaries", "Employees"),
    ("paye", Expense.Category.PAYE, Expense.Source.EMPLOYEE, "PAYE", "TRA"),
    ("nssf", Expense.Category.NSSF, Expense.Source.EMPLOYEE, "NSSF · employee share", "NSSF"),
    ("employer_nssf", Expense.Category.NSSF, Expense.Source.EMPLOYER, "NSSF · employer share", "NSSF"),
    ("nhif", Expense.Category.NHIF, Expense.Source.EMPLOYEE, "NHIF · employee share", "NHIF"),
    ("employer_nhif", Expense.Category.NHIF, Expense.Source.EMPLOYER, "NHIF · employer share", "NHIF"),
    ("heslb", Expense.Category.HESLB, Expense.Source.EMPLOYEE, "HESLB loan repayments", "HESLB"),
    ("sdl", Expense.Category.SDL, Expense.Source.EMPLOYER, "Skills Development Levy (SDL)", "TRA"),
    ("wcf", Expense.Category.WCF, Expense.Source.EMPLOYER, "Workers Compensation Fund (WCF)", "WCF"),
]

TOTAL_FIELDS = ["gross", "nssf", "paye", "heslb", "nhif", "other_total", "total_deductions", "net",
                "employer_nssf", "employer_nhif", "sdl", "wcf", "employer_total"]


class PayrollExists(Exception):
    """A payroll for that month has already been made (and is not cancelled)."""


class NotPending(Exception):
    """The payroll has already been approved or cancelled."""


def live_payrolls():
    """Payrolls that hold their month: pending or approved."""
    return Payroll.objects.exclude(status=Payroll.Status.CANCELLED)


def eligible_employees():
    """Active employees with a gross salary: the people a new payroll pays."""
    return (Employee.objects.filter(is_active=True, gross_salary__gt=0)
            .select_related("department").prefetch_related("other_deductions")
            .order_by("first_name", "last_name"))


def entry_for(employee, company):
    """An unsaved PayrollEntry with the employee's pay this month."""
    b = SalaryBreakdown.for_employee(employee, company)
    others = [{"name": line.name, "basis": line.basis, "amount": str(line.amount)} for line in b.others]
    return PayrollEntry(
        employee=employee,
        employee_no=employee.employee_no or "",
        full_name=employee.full_name,
        email=employee.email,
        job_title=employee.job_title,
        department=employee.department.name if employee.department else "",
        gross=b.gross, taxable=b.taxable,
        nssf=b.amount("nssf"), paye=b.amount("paye"), heslb=b.amount("heslb"), nhif=b.amount("nhif"),
        other_total=money(sum((line.amount for line in b.others), ZERO)),
        total_deductions=b.total, net=b.net, other_deductions=others,
        employer_nssf=b.amount("employer_nssf"), employer_nhif=b.amount("employer_nhif"),
        sdl=b.amount("sdl"), wcf=b.amount("wcf"), employer_total=b.employer_total,
    )


def totals(entries):
    sums = {name: sum((getattr(e, name) for e in entries), ZERO) for name in TOTAL_FIELDS}
    sums["count"] = len(entries)
    sums["cost"] = sums["gross"] + sums["employer_total"]
    return sums


def other_key(name):
    return "other:" + " ".join(name.lower().split())


def expense_lines(entries):
    """What the payroll costs, split the way it is recorded as expenses.

    Net salaries + every employee deduction = total gross, and adding the
    employer contributions gives the total cost to the company."""
    lines = []
    for field, category, source, title, payee in EXPENSE_PLAN:
        lines.append({"key": field, "category": category, "source": source, "title": title, "payee": payee,
                      "amount": sum((getattr(e, field) for e in entries), ZERO)})
    others = OrderedDict()
    for e in entries:
        for o in e.other_deductions:
            key = other_key(o["name"])
            line = others.setdefault(key, {"key": key, "category": Expense.Category.DEDUCTION,
                                           "source": Expense.Source.EMPLOYEE, "title": o["name"].strip(),
                                           "payee": o["name"].strip(), "amount": ZERO})
            line["amount"] += Decimal(o["amount"])
    lines += list(others.values())
    for line in lines:
        line["tone"] = Expense(category=line["category"]).tone
        line["source_label"] = Expense.Source(line["source"]).label
    return lines


def create_payroll(year, month, employees, user, company):
    """Submit the payroll for a month. It waits for approval; no expense is recorded yet."""
    entries = [entry_for(e, company) for e in employees]
    if not entries:
        raise ValueError("Choose at least one employee.")
    negative = [e.full_name for e in entries if e.net < 0]
    if negative:
        raise ValueError(f"Deductions are more than the gross salary for {', '.join(negative)}. "
                         "Fix their salary or leave them out.")
    sums = totals(entries)
    pay_date = Payroll.last_day(year, month)
    try:
        with transaction.atomic():
            if live_payrolls().filter(year=year, month=month).exists():
                raise PayrollExists
            payroll = Payroll.objects.create(
                year=year, month=month, pay_date=pay_date, currency=company.currency,
                nssf_rate=company.nssf_rate, nhif_rate=company.nhif_rate, heslb_rate=company.heslb_rate,
                employer_nssf_rate=company.employer_nssf_rate, employer_nhif_rate=company.employer_nhif_rate,
                sdl_rate=company.sdl_rate, wcf_rate=company.wcf_rate,
                employee_count=sums["count"], total_gross=sums["gross"], total_deductions=sums["total_deductions"],
                total_net=sums["net"], total_employer=sums["employer_total"], total_cost=sums["cost"],
                created_by=user,
            )
            for e in entries:
                e.payroll = payroll
            PayrollEntry.objects.bulk_create(entries)
            PayrollAction.objects.create(payroll=payroll, kind=PayrollAction.Kind.SUBMITTED, by=user)
    except IntegrityError:  # someone else recorded the same month a moment earlier
        raise PayrollExists
    return payroll


def _decide(payroll_id, user, status, note):
    """Lock the payroll, check it is still pending and mark the decision. Returns the payroll."""
    payroll = Payroll.objects.select_for_update().get(pk=payroll_id)
    if payroll.status != Payroll.Status.PENDING:
        raise NotPending
    payroll.status, payroll.decided_by, payroll.decided_at, payroll.decision_note = status, user, timezone.now(), note
    payroll.save(update_fields=["status", "decided_by", "decided_at", "decision_note"])
    PayrollAction.objects.create(payroll=payroll, kind=status, by=user, note=note)
    return payroll


def approve_payroll(payroll, user, note=""):
    """Approve the payroll: release the payslips and queue its payments (net salaries, each
    deduction's total) for payment initiation. Its costs are recorded as expenses payment by
    payment, when a director releases each one with the SMS code."""
    with transaction.atomic():
        payroll = _decide(payroll.pk, user, Payroll.Status.APPROVED, note.strip())
        # The money still has to reach everyone: one payment per receiver, for payment initiation.
        # Each payment's expenses are recorded when a director releases it with the SMS code.
        from .disbursement import create_payments
        create_payments(payroll, user)
    return payroll


def cancel_payroll(payroll, user, reason):
    """Turn a pending payroll down. Nothing is recorded and the month can be run again."""
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("Give a reason for cancelling.")
    with transaction.atomic():
        return _decide(payroll.pk, user, Payroll.Status.CANCELLED, reason)
