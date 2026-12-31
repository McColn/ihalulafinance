"""
Approvals: one page for every final decision a director (or anyone with the
right) takes, in one sidebar link.

- Payment requests (dokezo): approved and sent to an accountant, who completes
  the payment with an SMS code (payments.services); it does not come back here;
- Payroll payments (net salaries, NSSF, PAYE...) sent by the accountants, released
  with an SMS code (payroll.disbursement);
- Payrolls submitted for approval (payroll.services).

Tabs: New (to decide), Approved and Cancelled, each filterable by kind.
"""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from employees import ranks
from django.utils.translation import gettext, gettext_lazy

KINDS = [
    ("request", gettext_lazy("Payment requests"), "send"),
    ("payment", gettext_lazy("Payroll payments"), "banknote"),
    ("payroll", gettext_lazy("Payrolls"), "file"),
]
TABS = [("new", gettext_lazy("New"), "inbox"), ("approved", gettext_lazy("Approved"), "check"), ("cancelled", gettext_lazy("Cancelled"), "x")]


def allowed_kinds(user):
    """Which kinds of decision this person takes."""
    return {
        "request": ranks.can_approve(user),
        "payment": user.has_perm("payroll.disburse_payroll"),
        "payroll": user.has_perm("payroll.approve_payroll"),
    }


def can_open(user):
    return any(allowed_kinds(user).values())


# ---------------------------------------------------------------- what waits
def new_requests(user):
    from payments import services as flow
    from payments.models import PaymentRequest
    qs = (PaymentRequest.objects.filter(status=PaymentRequest.Status.IN_REVIEW, holder_id__in=ranks.desk_ids(user))
          .select_related("requested_by", "requested_by__department").order_by("updated_at"))
    found = []
    for r in qs:
        if flow.can_approve(user, r):
            r.last_note = r.steps.exclude(note="").select_related("author").order_by("-pk").first()
            found.append(r)
    return found


def new_payments(user):
    from payroll import disbursement
    from payroll.models import PayrollPayment
    payments = list(PayrollPayment.objects.filter(status=PayrollPayment.Status.PENDING)
                    .select_related("payroll", "initiated_by").prefetch_related("lines"))
    for p in payments:
        p.decidable = disbursement.can_approve(user, p)
        p.line_list = [line for line in p.lines.all() if line.state == "unpaid"]
        p.by_snippe = sum(1 for line in p.line_list if line.via_snippe)
    return payments


def new_payrolls(user):
    from payroll.models import Payroll
    from payroll.views import can_decide
    payrolls = list(Payroll.objects.filter(status=Payroll.Status.PENDING).select_related("created_by"))
    for p in payrolls:
        p.decidable = can_decide(user, p)
    return payrolls


def count_new(user):
    """For the sidebar badge: everything this person can decide now."""
    may = allowed_kinds(user)
    total = 0
    if may["request"]:
        total += len(new_requests(user))
    if may["payment"]:
        total += sum(1 for p in new_payments(user) if p.decidable)
    if may["payroll"]:
        total += sum(1 for p in new_payrolls(user) if p.decidable)
    return total


# ---------------------------------------------------------------- decided
def _row(kind, title, sub, url, amount, currency, by, at, note=""):
    return {"kind": kind, "kind_label": dict((k, l) for k, l, _ in KINDS)[kind],
            "icon": dict((k, i) for k, _, i in KINDS)[kind], "title": title, "sub": sub, "url": url,
            "amount": amount, "currency": currency, "by": by, "at": at, "note": note}


def approved_rows(user, may):
    from payments import services as flow
    from payroll.models import Payroll, PayrollPayment
    rows = []
    if may["request"]:
        for r in (flow.visible_to(user).filter(approved_by__isnull=False)
                  .select_related("approved_by", "paid_by", "requested_by").order_by("-approved_at")[:300]):
            if r.status == "paid":  # paid with the SMS code: recorded in expenses
                rows.append(_row("request", r.title, f"{r.number} · paid & recorded in expenses",
                                 r.get_absolute_url(), r.amount, r.currency, r.paid_by,
                                 r.steps.filter(action="paid").values_list("created_at", flat=True).last()
                                 or r.approved_at))
            else:
                rows.append(_row("request", r.title, f"{r.number} · {r.get_status_display()}",
                                 r.get_absolute_url(), r.amount, r.currency, r.approved_by, r.approved_at))
    if may["payment"]:
        for p in (PayrollPayment.objects.filter(status__in=[PayrollPayment.Status.PAID, PayrollPayment.Status.SENDING])
                  .select_related("payroll", "approved_by").order_by("-approved_at")[:300]):
            rows.append(_row("payment", f"{p.title} · {p.payroll.label}", f"{p.number} · to {p.payee}" + (" · being sent with Snippe" if p.is_sending else ""),
                             p.get_absolute_url(), p.amount, p.payroll.currency, p.approved_by, p.approved_at))
    if may["payroll"]:
        for p in (Payroll.objects.filter(status=Payroll.Status.APPROVED)
                  .select_related("decided_by").order_by("-decided_at")[:300]):
            rows.append(_row("payroll", gettext("Payroll · {0}").format(p.label), gettext("{0} employees · net {1:,.0f}").format(p.employee_count, p.total_net),
                             p.get_absolute_url(), p.total_cost, p.currency, p.decided_by, p.decided_at,
                             p.decision_note))
    return sorted(rows, key=lambda r: r["at"] or timezone.now(), reverse=True)


def cancelled_rows(user, may):
    from payments import services as flow
    from payments.models import RequestStep
    from payroll.models import PaymentAction, Payroll
    rows = []
    if may["request"]:
        steps = (RequestStep.objects.filter(action=RequestStep.Action.CANCELLED,
                                            request__in=flow.visible_to(user))
                 .select_related("request", "author").order_by("-created_at")[:300])
        for s in steps:
            r = s.request
            rows.append(_row("request", r.title, r.number, r.get_absolute_url(), r.amount, r.currency, s.author,
                             s.created_at, s.note))
    if may["payment"]:
        for a in (PaymentAction.objects.filter(kind=PaymentAction.Kind.RETURNED)
                  .select_related("payment", "payment__payroll", "by")[:300]):
            p = a.payment
            rows.append(_row("payment", f"{p.title} · {p.payroll.label}",
                             gettext("{0} · returned to the accountant · now {1}").format(p.number, p.get_status_display().lower()),
                             p.get_absolute_url(), p.amount, p.payroll.currency, a.by, a.at, a.note))
    if may["payroll"]:
        for p in (Payroll.objects.filter(status=Payroll.Status.CANCELLED)
                  .select_related("decided_by").order_by("-decided_at")[:300]):
            rows.append(_row("payroll", gettext("Payroll · {0}").format(p.label), gettext("{0} employees").format(p.employee_count), p.get_absolute_url(),
                             p.total_cost, p.currency, p.decided_by, p.decided_at, p.decision_note))
    return sorted(rows, key=lambda r: r["at"] or timezone.now(), reverse=True)


@login_required
def approvals(request):
    user = request.user
    may = allowed_kinds(user)
    if not any(may.values()):
        raise PermissionDenied
    from core.sms import delivers_for_real
    from payments.services import payment_officers
    from payroll.models import PayrollPayment
    from payroll.payment_views import group_by_payroll

    tab = request.GET.get("tab") if request.GET.get("tab") in dict((k, 1) for k, _l, _i in TABS) else "new"
    kind = request.GET.get("kind", "")
    if kind not in may or not may.get(kind):
        kind = ""
    show = {k: may[k] and (not kind or kind == k) for k in may}

    requests = new_requests(user) if may["request"] else []
    payments = new_payments(user) if may["payment"] else []
    payrolls = new_payrolls(user) if may["payroll"] else []
    approved = approved_rows(user, may)
    cancelled = cancelled_rows(user, may)
    with_accountant = (list(PayrollPayment.objects.filter(status=PayrollPayment.Status.WAITING))
                       if may["payment"] else [])
    today = timezone.localdate()
    approved_month = [r for r in approved
                      if r["at"] and timezone.localtime(r["at"]).date().replace(day=1) == today.replace(day=1)]
    counts_new = {"request": len(requests), "payment": len(payments), "payroll": len(payrolls)}

    def only(rows):
        return [r for r in rows if show[r["kind"]]]

    try:
        open_id = int(request.GET.get("open", "").removeprefix("req-"))
    except ValueError:
        open_id = None
    here = reverse("approvals")
    return render(request, "core/approvals.html", {
        "tab": tab, "kind": kind,
        "tabs": [{"key": k, "label": l, "icon": i,
                  "count": {"new": sum(counts_new[x] for x in may if may[x]), "approved": None,
                            "cancelled": None}[k]} for k, l, i in TABS],
        "kinds": [{"key": k, "label": l, "icon": i, "count": counts_new[k] if tab == "new" else None}
                  for k, l, i in KINDS if may[k]],
        "show": show, "may": may,
        # New
        "requests": requests if show["request"] else [], "payers": list(payment_officers()),
        "requests_total": sum((r.amount for r in requests), 0),
        "request_count": len(requests),
        "pending_payments": payments, "payment_groups": group_by_payroll(payments) if show["payment"] else [],
        "payments_total": sum((p.amount for p in payments), 0),
        "payments_decidable": sum(1 for p in payments if p.decidable),
        "pending": payrolls if show["payroll"] else [],
        "payrolls_total": sum((p.total_cost for p in payrolls), 0),
        "new_count": sum(counts_new[x] for x in may if may[x]),
        # Decided
        "approved": only(approved), "cancelled": only(cancelled),
        "approved_month_total": sum((r["amount"] for r in approved_month), 0),
        "approved_month_count": len(approved_month),
        "with_accountant": len(with_accountant),
        "with_accountant_total": sum((p.amount for p in with_accountant), 0),
        "sms_live": delivers_for_real(), "open": open_id,
        "next_new": f"{here}?tab=new", "next_requests": here,
    })
