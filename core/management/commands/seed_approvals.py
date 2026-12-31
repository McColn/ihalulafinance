"""
python manage.py seed_approvals [--reset]

Sample data for trying the Approvals page: payment requests on the Director's
desk to approve, some with the accountant to pay,
payroll payments sent by the accountant, a payroll to approve, and some
already approved or cancelled, so every tab (New, Approved, Cancelled) has
something. It goes through the real workflow, SMS codes included.

Logins (password Demo@12345):
  director@example.com    Director: approves everything, with SMS codes
  accountant@example.com  Accountant: Payment initiation
  hr@example.com          HR / payroll officer: runs payrolls
  staff@example.com       Staff member who writes payment requests
--reset removes what an earlier run added (its payrolls and requests) first.
Do not run it on a production database.
"""
import re
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone

MARK = "[demo approvals]"
PASSWORD = "Demo@12345"
D = Decimal


class Command(BaseCommand):
    help = "Add sample payment requests, payrolls and payroll payments for trying the Approvals page."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Remove data from an earlier run first.")

    def handle(self, *args, reset=False, **options):
        from payments.models import PaymentRequest
        from payroll.models import Payroll

        earlier = Payroll.objects.filter(notes=MARK).exists() or PaymentRequest.objects.filter(
            purpose__endswith=MARK).exists()
        from finance.models import Income
        if earlier and not reset:
            if not Income.objects.filter(notes=MARK).exists():  # added later: top up without a reset
                with transaction.atomic():
                    self.money_in(self.people())
                self.stdout.write(self.style.SUCCESS("Sample money in added to the cash flow."))
                return
            raise CommandError("Sample approvals are already there. Run with --reset to make them again.")
        if reset:
            from finance.models import Expense
            seeded = PaymentRequest.objects.filter(purpose__endswith=MARK)
            Expense.objects.filter(payment_request__in=seeded).delete()  # they would outlive their request
            seeded.delete()
            Payroll.objects.filter(notes=MARK).delete()  # its entries, payments and expenses go with it
            Income.objects.filter(notes=MARK).delete()
        # Codes are read back from memory instead of the console while seeding.
        with override_settings(SMS_BACKEND="locmem", OTP_BY_SMS=True, OTP_BY_EMAIL=False), transaction.atomic():
            people = self.people()
            self.requests(people)
            self.payrolls(people)
            self.money_in(people)
        self.stdout.write(self.style.SUCCESS("Sample approvals added."))
        self.stdout.write(
            "\nSign in (password Demo@12345):\n"
            "  director@example.com    Approvals: approve requests (the accountant then pays them)\n"
            "                          and release payroll payments with the SMS code\n"
            "                          (printed in the server console when you press Send code / Approve)\n"
            "  accountant@example.com  Payment initiation: pay approved requests (account, then SMS code);\n"
            "                          Payroll tab: confirm accounts and press Pay\n"
            "                          Cash flow: money in and expenses, Record money in, Excel\n"
            "  hr@example.com          Payroll: run and submit payrolls\n"
            "  staff@example.com       Payment requests: write a new one\n")

    # ------------------------------------------------------------------ money in
    def money_in(self, p):
        """Money the company received over the last months, for the cash flow page."""
        from finance.models import Income
        today = timezone.localdate()
        C, M = Income.Category, Income.Method
        rows = [
            (0, 3, C.CONTRACT, "Website project — phase 2", "Kilimo Bora Ltd", "18500000", M.BANK,
             "CRDB 0150 100 200 300", "FT26350KB2"),
            (0, 8, C.SALES, "Office furniture sale", "Upendo Traders", "2350000", M.MOBILE, "M-Pesa till 556677",
             "QK83HD72LS"),
            (0, 12, C.FEES, "Consultancy fees — December", "Tanga Water Authority", "6400000", M.BANK,
             "NMB 2011 0000 777", "TWA-INV-0412"),
            (1, 2, C.GRANT, "Training grant", "Youth Skills Fund", "12000000", M.BANK, "CRDB 0150 100 200 300",
             "YSF-2026-118"),
            (1, 15, C.SALES, "Printing services", "Walk-in customers", "870000", M.CASH, "Cash box", "RC-00231"),
            (1, 20, C.INTEREST, "Savings account interest", "CRDB Bank", "145000", M.BANK,
             "CRDB 0150 100 200 300", ""),
            (2, 5, C.CONTRACT, "Website project — phase 1", "Kilimo Bora Ltd", "15000000", M.BANK,
             "CRDB 0150 100 200 300", "FT26290KB1"),
            (2, 18, C.REFUND, "TRA VAT refund", "Tanzania Revenue Authority", "3100000", M.CHEQUE,
             "NMB 2011 0000 777", "CHQ 004512"),
            (3, 10, C.CAPITAL, "Capital from the owners", "Board of Directors", "25000000", M.BANK,
             "NMB 2011 0000 777", "BRD-RES-07"),
        ]
        for months_back, day, category, title, payer, amount, method, account, ref in rows:
            y, m = today.year, today.month - months_back
            while m < 1:
                y, m = y - 1, m + 12
            date = min(today, today.replace(year=y, month=m, day=min(day, 28)))
            Income.objects.create(date=date, category=category, title=title, received_from=payer,
                                  amount=D(amount), method=method, account=account, reference=ref,
                                  notes=MARK, created_by=p["accountant"])

    # ------------------------------------------------------------------ people
    def people(self):
        from accounts.models import Role
        from accounts.permissions import catalog_permissions
        from employees.management.commands.seed_demo import ROLES
        from employees.models import Department, Employee, LeadershipRank
        from employees.rank_defaults import seed as seed_ranks

        seed_ranks(LeadershipRank)
        perms = catalog_permissions()
        for name, keys in ROLES.items():
            role, _ = Role.objects.get_or_create(name=name)
            role.permissions.add(*[perms[k] for k in keys if k in perms])
        roles = {r.name: r for r in Role.objects.filter(name__in=ROLES)}
        director_rank = LeadershipRank.objects.filter(can_approve=True).order_by("-level").first()
        head_rank = LeadershipRank.objects.filter(for_department_heads=True).first()
        finance, _ = Department.objects.get_or_create(name="Finance", defaults={"code": "FIN", "color": "green"})
        ops, _ = Department.objects.get_or_create(name="Operations", defaults={"code": "OPS", "color": "amber"})
        hashed = make_password(PASSWORD)

        def person(email, first, last, phone, **extra):
            role = extra.pop("role", None)
            e = Employee.objects.filter(email=email).first()
            if e is None:
                Employee.objects.filter(phone=phone).update(phone=None)  # keep phone numbers unique
                e = Employee(email=email, first_name=first, last_name=last, phone=phone, password=hashed, **extra)
                e.save()
            if role:
                e.groups.add(roles[role])
            return e

        director = person("director@example.com", "Daudi", "Mkurugenzi", "+255700100001", job_title="Managing Director",
                          rank=director_rank, department=ops, role="Director", gross_salary=D("6500000"),
                          bank_name="CRDB Bank", bank_account_number="0150100100001")
        accountant = person("accountant@example.com", "Amina", "Hesabu", "+255700100002", job_title="Chief Accountant",
                            department=finance, role="Accountant", gross_salary=D("3200000"),
                            bank_name="NMB Bank", bank_account_number="20110000002")
        hr = person("hr@example.com", "Halima", "Rasilimali", "+255700100003", job_title="HR & Payroll Officer",
                    department=finance, role="HR Manager", gross_salary=D("2400000"),
                    mobile_money_network="M-Pesa", mobile_money_number="+255754100003")
        head = person("head@example.com", "Hamisi", "Kiongozi", "+255700100004", job_title="Head of Operations",
                      department=ops, rank=head_rank, gross_salary=D("4100000"),
                      bank_name="NBC Bank", bank_account_number="011103000004")
        staff = person("staff@example.com", "Sara", "Mfanyakazi", "+255700100005", job_title="Operations Officer",
                       department=ops, manager=head, gross_salary=D("1250000"))  # no account: the accountant adds one
        if ops.head_id is None:
            ops.head = head
            ops.save()
        return {"director": director, "accountant": accountant, "hr": hr, "head": head, "staff": staff}

    # ------------------------------------------------------------------ payment requests
    def requests(self, p):
        from core.models import CompanySettings
        from payments import services as flow
        from payments.models import PaymentRequest, RequestStep

        currency = CompanySettings.load().currency
        A = RequestStep.Action

        def on_directors_desk(title, category, amount, payee, purpose, minute):
            req = PaymentRequest.objects.create(
                title=title, category=category, amount=D(amount), currency=currency, payee=payee,
                purpose=f"{purpose}\n\n{MARK}", requested_by=p["staff"], holder=p["director"],
                needed_by=timezone.localdate() + timedelta(days=7))
            req.participants.add(p["staff"], p["head"], p["director"])
            RequestStep.objects.create(request=req, action=A.SUBMITTED, author=p["staff"], to_user=p["head"],
                                       note=purpose)
            RequestStep.objects.create(request=req, action=A.FORWARDED, author=p["head"], to_user=p["director"],
                                       note=minute)
            return req

        # New: waiting for the Director's final approval.
        on_directors_desk("Printer toner and paper for the Operations office", "supplies", "385000", "Office Mart Ltd",
                          "We are out of toner for both printers and have two weeks of paper left.",
                          "Recommended. This is the lowest of three quotations.")
        on_directors_desk("Field visit to Arusha branch: transport and allowances", "travel", "1240000",
                          "Sara Mfanyakazi", "Three days at the Arusha branch for the stock count.",
                          "Supported. The stock count is due before year end.")
        on_directors_desk("Generator service and spare parts", "maintenance", "2150000", "PowerTech Services",
                          "The standby generator failed its monthly test; quotation attached on the file.",
                          "Urgent: we have no backup power. Recommended for approval.")

        def approve(req):
            flow.approve(req, p["director"], p["accountant"], "Approved. Please pay.")
            req.refresh_from_db()
            return req

        def prepare(req, method, institution, name, number, note="", receipt=False):
            flow.prepare(req, p["accountant"], method, institution, name, number,
                         note or "Checked against the invoice.", receipt_required=receipt)
            req.refresh_from_db()
            return req

        # With the accountant: approved, the payment details still to enter.
        approve(on_directors_desk("Internet subscription, January", "utilities", "450000", "FastNet Tanzania",
                                  "Monthly fibre subscription for head office.", "Recommended."))
        # With the accountant: details entered, to complete with the SMS code.
        prepare(approve(on_directors_desk("Laptop for the new accountant", "equipment", "2800000", "Tech Hub Ltd",
                                          "The new accountant starts next week and needs a laptop.", "Recommended.")),
                "bank", "CRDB Bank", "TECH HUB LIMITED", "0150388776600", "Invoice TH-2291", receipt=True)
        prepare(approve(on_directors_desk("Fuel for the delivery van", "travel", "320000", "Juma Dereva",
                                          "Fuel for deliveries to Kibaha and Bagamoyo this week.", "Supported.")),
                "mobile", "M-Pesa", "JUMA DEREVA", "+255754556677")
        # Paid: approved, then paid by the accountant with the code (Approved tab, recorded in expenses).
        # The accountant asked for a receipt: the requester gets a red "receipt to upload".
        paid = prepare(approve(on_directors_desk("Office cleaning, December", "services", "600000", "Safi Cleaners",
                                                 "Monthly cleaning contract.", "Recommended.")),
                       "bank", "NMB Bank", "SAFI CLEANERS CO", "20110099887", "Invoice SC-1204", receipt=True)
        flow.send_payment_code(paid, p["accountant"])
        flow.release(paid, p["accountant"], last_code(), "Paid.")
        # Cancelled by the Director.
        cancelled = on_directors_desk("Team lunch for the year-end meeting", "other", "900000", "Seaside Grill",
                                      "Lunch for 30 staff after the year-end meeting.", "Forwarded for your decision.")
        flow.cancel(cancelled, p["director"], "Not in this year's budget. Plan it for the next quarter instead.")

    # ------------------------------------------------------------------ payrolls
    def payrolls(self, p):
        from core.models import CompanySettings
        from payroll import disbursement
        from payroll.models import Payroll
        from payroll.services import (approve_payroll, cancel_payroll, create_payroll, eligible_employees,
                                      live_payrolls)

        company = CompanySettings.load()
        today = timezone.localdate()
        taken = set(live_payrolls().values_list("year", "month"))
        free = []
        y, m = (today.year + (today.month == 12), today.month % 12 + 1)  # next month is the latest allowed
        while len(free) < 2 and y > today.year - 3:
            if (y, m) not in taken:
                free.append((y, m))
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        if len(free) < 2:
            raise CommandError("No free months for sample payrolls (the last three years are all paid).")
        employees = list(eligible_employees()[:25])
        (paid_y, paid_m), (new_y, new_m) = free[1], free[0]

        # Paid month: approved, its payments in every state.
        payroll = create_payroll(paid_y, paid_m, employees, p["hr"], company)
        Payroll.objects.filter(pk=payroll.pk).update(notes=MARK)
        approve_payroll(payroll, p["director"], "Approved for payment.")
        payments = {x.key: x for x in payroll.payments.all()}
        accounts = {"paye": ("NMB Bank", "TRA-PAYE-0011", "Control no. 991100234567"),
                    "nssf": ("CRDB Bank", "NSSF-COLL-0145", "Employer no. 10023"),
                    "nhif": ("NBC Bank", "NHIF-0332211", "Employer no. 4410"),
                    "sdl": ("NMB Bank", "TRA-SDL-0011", "Control no. 991100234568"),
                    "wcf": ("CRDB Bank", "WCF-0099812", ""), "heslb": ("CRDB Bank", "HESLB-0100223", "")}
        for key, payment in payments.items():
            for line in payment.lines.all():
                if key in accounts:
                    line.method, (line.institution, line.account_number, line.reference) = "bank", accounts[key]
                    line.save()
                elif not line.is_complete:  # employees without an account: the accountant used mobile money
                    line.method, line.institution, line.edited = "mobile", "M-Pesa", True
                    line.account_number = line.entry.employee.phone if line.entry and line.entry.employee and \
                        line.entry.employee.phone else "+255700199999"
                    line.save()
                elif payment.key not in ("net",):
                    line.method = line.method or "bank"
                    line.institution = line.institution or "NMB Bank"
                    line.account_number = line.account_number or f"ACC-{key.upper()}"
                    line.save()
        # Released (Approved tab): NHIF.  Cancelled (returned): SDL.  New: net salaries, PAYE, NSSF.
        # The rest stay with the accountant.
        for key in ("nhif", "sdl", "net", "paye", "nssf"):
            if key in payments:
                disbursement.initiate(payments[key], p["accountant"], "Accounts confirmed.")
        if "nhif" in payments:
            token, _ = disbursement.request_token(p["director"], [payments["nhif"].pk])
            disbursement.approve(p["director"], token.pk, last_code(), [payments["nhif"].pk], "Released.")
        if "sdl" in payments:
            payments["sdl"].refresh_from_db()
            disbursement.return_payment(payments["sdl"], p["director"],
                                        "The SDL control number has expired. Get a new one from TRA.")

        # New month: a payroll waiting for approval, after a cancelled first attempt.
        first = create_payroll(new_y, new_m, employees[:-1], p["hr"], company)
        Payroll.objects.filter(pk=first.pk).update(notes=MARK)
        cancel_payroll(first, p["director"], "Overtime for the Operations team is missing.")
        again = create_payroll(new_y, new_m, employees, p["hr"], company)
        Payroll.objects.filter(pk=again.pk).update(notes=MARK)
        self.stdout.write(f"Payrolls: {payroll.label} approved (payments in every state), "
                          f"{again.label} waiting for approval, an earlier {first.label} cancelled.")


def last_code():
    from core import sms
    return re.match(r"(\d{6}) ", sms.outbox[-1]["text"]).group(1)
