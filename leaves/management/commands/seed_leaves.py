"""
python manage.py seed_leaves [--reset]

Sample leave history for the existing employees, going through the same steps as the
pages (apply, approve along the flow, reject, upload and verify a certificate):

* annual leave taken earlier in the year, and some waiting for approval;
* someone on leave today, and leave starting soon;
* sick leave with its certificate verified, one waiting to be verified, and one still
  to be uploaded (the employee sees the red count);
* a request counted against another type because the first ran out, and a rejected one.

Employees who already have leave requests are left alone (unless --reset, which deletes
every leave request first). Do not run it on a production database.
"""
import random
from datetime import timedelta
from decimal import Decimal

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import CompanySettings
from employees.models import Employee
from leaves import services as flow
from leaves.certificate import certificate_pdf
from leaves.models import LeaveAdjustment, LeaveRequest, LeaveType

Status = LeaveRequest.Status


def workday(day, forward=True):
    while day.weekday() >= 5:
        day += timedelta(days=1 if forward else -1)
    return day


class Command(BaseCommand):
    help = "Create sample leave requests for existing employees (demo data)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete every leave request first.")

    def handle(self, *args, **opts):
        random.seed(7)
        if opts["reset"]:
            LeaveRequest.objects.all().delete()
            LeaveAdjustment.objects.filter(reason__startswith="Opening balance").delete()
        types = {t.code: t for t in LeaveType.objects.all()}
        if "AL" not in types or "SL" not in types:
            self.stderr.write("Leave types are missing: run migrate first (the seed is in leaves 0002).")
            return
        hr = next(iter(flow.managers()), None) or Employee.objects.filter(is_superuser=True).first()
        if hr is None:
            self.stderr.write("Nobody can manage leaves: run seed_demo first.")
            return
        self.hr, self.company = hr, CompanySettings.load()
        people = [e for e in Employee.objects.filter(is_active=True).select_related("department", "manager")
                  .order_by("pk") if not e.leave_requests.exists()]
        if not people:
            self.stdout.write("Every employee already has leave; use --reset to start over.")
            return
        self.today = timezone.localdate()
        made = 0
        for n, e in enumerate(people):
            made += self.history(e, n, types)
        self.stdout.write(self.style.SUCCESS(f"{made} leave requests for {len(people)} employees."))

    # ------------------------------------------------------------ helpers
    def request(self, e, t, start, days_long, reason, state="approved", **kw):
        """Apply (as HR, so past dates are allowed) and take it to `state`."""
        start = workday(start)
        end = start + timedelta(days=days_long - 1)
        try:
            with transaction.atomic():
                req = flow.apply(e, t, start, end, reason, kw.get("contact", ""), kw.get("handover"), by=self.hr)
                if state in ("approved", "partly"):
                    self.walk(req, last=state == "approved", new_type=kw.get("new_type"))
                elif state == "rejected":
                    flow.reject(req, self.approver(req), kw.get("why", "Too many people away that week."))
                req.refresh_from_db()
                cert = kw.get("cert")
                if cert and req.leave_type.needs_certificate:
                    pdf = certificate_pdf(req, self.company)
                    flow.upload_certificate(req, e, ContentFile(pdf, name="signed-certificate.pdf"),
                                            "Signed by the doctor at the clinic.")
                    if cert in ("verified", "rejected"):
                        flow.check_certificate(req, self.hr, cert == "verified",
                                               "" if cert == "verified" else "The stamp is not readable.")
            return 1
        except flow.NotAllowed:
            return 0

    def approver(self, req):
        people = flow.waiting_on(req)
        return people[0][0] if people else self.hr

    def walk(self, req, last=True, new_type=None):
        """Approve step by step; stop before the last one when last=False."""
        for _ in range(8):
            req.refresh_from_db()
            if req.status != Status.PENDING:
                return
            if not last and flow.is_final(req):
                return
            user = self.approver(req)
            if user.pk == req.employee_id:
                user = self.hr if self.hr.pk != req.employee_id else Employee.objects.filter(is_superuser=True) \
                    .exclude(pk=req.employee_id).first()
                if user is None:
                    return
            final = flow.is_final(req)
            flow.approve(req, user, random.choice(["", "Approved.", "Enjoy your leave.", "OK, handover noted."]),
                         new_type if final else None)

    # ------------------------------------------------------------ one employee's year
    def history(self, e, n, types):
        AL, SL, CL = types["AL"], types["SL"], types.get("CL")
        year_start = self.today.replace(month=1, day=1)
        colleague = Employee.objects.filter(is_active=True, department_id=e.department_id).exclude(pk=e.pk).first()
        made = 0
        # an opening balance carried in by HR for some
        if n % 5 == 0:
            flow.adjust(e, AL, self.today.year, Decimal("3"), "Opening balance from the old leave register", self.hr)
        # annual leave earlier in the year
        made += self.request(e, AL, year_start + timedelta(days=40 + n * 9 % 120), random.choice([5, 7, 10]),
                             "Family visit.", handover=colleague, contact="+255 7xx xxx xxx")
        if n % 2 == 0:
            made += self.request(e, AL, year_start + timedelta(days=200 + n * 5 % 60), random.choice([3, 5]),
                                 "Rest.", handover=colleague)
        # casual leave
        if CL and n % 3 == 1:
            made += self.request(e, CL, year_start + timedelta(days=90 + n * 3 % 50), 1, "Wedding in the family.")
        # sick leave with certificate (verified / to verify / to upload)
        kind = n % 4
        if kind == 0:
            made += self.request(e, SL, year_start + timedelta(days=150 + n % 30), 3, "Malaria.", cert="verified")
        elif kind == 1:
            made += self.request(e, SL, self.today - timedelta(days=10), 2, "Flu and fever.", cert="uploaded")
        elif kind == 2:
            made += self.request(e, SL, self.today - timedelta(days=4), 2, "Stomach infection.")
        # on leave today / starting soon / waiting for approval
        if n % 6 == 0:
            made += self.request(e, AL, workday(self.today - timedelta(days=2), False), 6, "Christmas holiday.",
                                 handover=colleague)
        elif n % 6 == 3:
            made += self.request(e, AL, self.today + timedelta(days=6), 5, "Travel upcountry.", handover=colleague)
        elif n % 6 in (1, 4):
            made += self.request(e, AL, self.today + timedelta(days=21 + n % 7), random.choice([4, 8]),
                                 "End of year rest.", state="pending", handover=colleague)
        elif n % 6 == 5:
            made += self.request(e, AL, self.today + timedelta(days=30), 3, "Personal matters.", state="partly")
        # a rejected one, and one counted against unpaid leave because annual leave ran out
        if n % 7 == 2:
            made += self.request(e, AL, self.today + timedelta(days=45), 4, "Short trip.", state="rejected")
        if n % 9 == 4 and "UL" in types:
            made += self.request(e, AL, year_start + timedelta(days=280), 20, "Long trip abroad.",
                                 new_type=types["UL"])
        return made
