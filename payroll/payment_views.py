"""Pages for paying an approved payroll: confirming accounts (accountants) and releasing the
money with a one-time code (final approvers). The workflow is in disbursement.py."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.models import ApprovalToken
from core.tokens import masked_phone
from core.sms import delivers_for_real
from payments import snippe
from payments.models import Payout

from . import disbursement as flow
from . import sending
from .forms import LineFormSet
from .models import PaymentLine, PayrollPayment
from django.utils.translation import gettext



def group_by_payroll(payments):
    """[{payroll, payments, total}] in the order the payments come."""
    groups = {}
    for p in payments:
        group = groups.setdefault(p.payroll_id, {"payroll": p.payroll, "payments": [], "total": 0})
        group["payments"].append(p)
        group["total"] += p.amount if p.is_paid else p.due
    return list(groups.values())


def _ids(data):
    return sorted({int(i) for i in data.getlist("ids") if str(i).isdigit()})


@login_required
def payroll_payment(request, pk):
    """One payment: who receives what, on which account. Accountants confirm or change the
    accounts here and press Pay to send it for final approval."""
    payment = get_object_or_404(PayrollPayment.objects.select_related("payroll", "initiated_by", "approved_by"),
                                pk=pk)
    user = request.user
    if not flow.can_view(user, payment):
        raise PermissionDenied
    editable = flow.can_edit(user, payment)
    lines = sending.lines_with_payouts(payment)
    unpaid = lines.filter(state=PaymentLine.State.UNPAID)  # the paid ones can no longer be changed
    formset = None
    snippe_on = snippe.enabled()
    if request.method == "POST":
        if not editable:
            messages.error(request, gettext("{0} can no longer be changed.").format(payment.number))
            return redirect(payment)
        action = request.POST.get("action", "save")
        try:
            if action == "reset":
                flow.reset_lines(payment, user)
                messages.success(request, gettext("The accounts were reset to the details on each profile."))
                return redirect(payment)
            formset = LineFormSet(request.POST, queryset=unpaid, prefix="lines")
            if formset.is_valid():
                changed = flow.save_lines(payment, user, formset.forms)
                if action == "pay":
                    flow.initiate(payment, user, request.POST.get("note", ""),
                                  via_snippe=snippe_on and "via_snippe" in request.POST)
                    messages.success(request, gettext("{0} · {1} was sent for final approval. The approvers have been notified.").format(payment.title, payment.payroll.label))
                    hand = unpaid.filter(via_snippe=False).count()
                    if hand and snippe_on and "via_snippe" in request.POST:
                        messages.info(request, gettext("Snippe cannot pay {0} of the receivers: pay them by hand once the director approves.").format(hand))
                    return redirect(reverse("payment_queue") + "?tab=payroll")
                if changed:
                    messages.success(request, gettext("Saved: {0} account{1} changed.").format(changed, 's' if changed != 1 else ''))
                else:
                    messages.info(request, gettext("Nothing was changed."))
                return redirect(payment)
            messages.error(request, gettext("Please correct the highlighted accounts."))
        except flow.NotAllowed as error:
            messages.error(request, str(error))
            return redirect(payment)
    if editable and formset is None:
        formset = LineFormSet(queryset=unpaid, prefix="lines")
    forms = {f.instance.pk: f for f in formset.forms} if formset else {}
    line_list = list(lines)
    rows = [(forms.get(line.pk), line) for line in line_list]
    if snippe_on and editable:
        problems = [(line.name, sending.problem(line, payment)) for line in line_list
                    if line.state == PaymentLine.State.UNPAID and line.is_complete]
    else:
        problems = []
    # Salaries go by Snippe unless the accountant chose otherwise; taxes often need a control number instead.
    tried = any(line.payout for line in line_list)
    return render(request, "payroll/payment_detail.html", {
        "payment": payment, "payroll": payment.payroll, "formset": formset, "rows": rows,
        "editable": editable, "can_approve": flow.can_approve(user, payment),
        "to_pay": sum(1 for line in line_list if line.state == PaymentLine.State.UNPAID),
        "arrived": sum(1 for line in line_list if line.state == PaymentLine.State.PAID),
        "via_snippe": any(line.via_snippe for line in line_list),
        "queued": sum(1 for line in line_list if line.payout and line.payout.status == Payout.Status.QUEUED),
        "can_stop": user.has_perm(flow.INITIATE_PERM) or user.has_perm(flow.APPROVE_PERM),
        "snippe_on": snippe_on, "snippe_problem": snippe.problem() if snippe_on else "",
        "snippe_test": not snippe.is_live(), "by_hand": [(name, why) for name, why in problems if why],
        "snippe_default": (payment.is_net or tried) and not snippe.problem(),
        "missing": sum(1 for line in line_list if line.state == PaymentLine.State.UNPAID and not line.is_complete),
        "edited": sum(1 for line in line_list if line.edited),
        "mobile": sum(1 for line in line_list if line.method == "mobile"),
        "actions": payment.actions.select_related("by"),
    })


@login_required
def payroll_payment_sending(request, pk):
    """The page asks by itself (GET): that also sends more of what the director released. The buttons (POST) ask
    again, repeating with the same key what Snippe never received, or stop what has not been sent yet."""
    payment = get_object_or_404(PayrollPayment.objects.select_related("payroll"), pk=pk)
    user = request.user
    if not (user.has_perm(flow.INITIATE_PERM) or user.has_perm(flow.APPROVE_PERM)):
        raise PermissionDenied
    error = ""
    try:
        if request.method == "POST" and request.POST.get("action") == "stop":
            stopped = sending.stop(payment, user)
            messages.info(request, gettext("{0} not sent. Those already sent cannot be stopped.").format(stopped))
        else:
            sending.advance(payment, resend=request.method == "POST")
    except (snippe.SnippeError, flow.NotAllowed) as problem:
        error = str(problem)
    payment.refresh_from_db()
    lines = payment.lines.all()
    arrived = sum(1 for line in lines if line.state == PaymentLine.State.PAID)
    if request.method != "POST":
        queued = sending.payouts_of(payment).filter(status=Payout.Status.QUEUED).exists()
        return JsonResponse({"status": payment.status, "progress": f"{arrived} / {len(lines)}",
                             "more": queued and not snippe.problem()})
    if error:
        messages.error(request, error)
    elif request.POST.get("action") != "stop":
        messages.info(request, gettext("Paid so far: {0} of {1}.").format(arrived, len(lines)))
    return redirect(payment)


@require_POST
@login_required
def payroll_payment_return(request, pk):
    payment = get_object_or_404(PayrollPayment.objects.select_related("payroll"), pk=pk)
    try:
        flow.return_payment(payment, request.user, request.POST.get("note", ""))
    except flow.NotAllowed as error:
        messages.error(request, str(error))
    else:
        messages.success(request, gettext("{0} was cancelled and returned to the accountant.").format(payment.number))
    return redirect(reverse("approvals") + "?tab=cancelled")


@require_POST
@login_required
def payment_token(request):
    """Send the approver a one-time code for the chosen payments, then ask for it."""
    if not request.user.has_perm(flow.APPROVE_PERM):
        raise PermissionDenied
    ids = _ids(request.POST)
    try:
        token, _payments = flow.request_token(request.user, ids)
    except flow.NotAllowed as error:
        messages.error(request, str(error))
        return redirect("approvals")
    return redirect(reverse("payment_confirm", args=[token.pk]) + "?" + "&".join(f"ids={i}" for i in ids))


@login_required
def payment_confirm(request, token):
    """Type the code to release the payments it was sent for."""
    user = request.user
    if not user.has_perm(flow.APPROVE_PERM):
        raise PermissionDenied
    token = ApprovalToken.objects.filter(pk=token, user=user, purpose=flow.TOKEN_PURPOSE).first()
    if token is None:
        raise Http404(gettext("No such approval code."))
    ids = _ids(request.POST if request.method == "POST" else request.GET)
    code_error = ""
    try:
        payments = flow._approvable(user, ids)
    except flow.NotAllowed as error:
        messages.error(request, str(error))
        return redirect("approvals")
    if request.method == "POST":
        released = {p.pk: p.due for p in payments}
        try:
            done = flow.approve(user, token.pk, request.POST.get("code", ""), ids, request.POST.get("note", ""))
        except flow.NotAllowed as error:
            messages.error(request, str(error))
            code_error = str(error)
            token.refresh_from_db()
        else:
            on_the_way = [p for p in done if p.is_sending]
            if on_the_way:
                messages.success(request, gettext("Approved. Snippe is sending the money: keep this page open until it is finished."))
                return redirect(on_the_way[0])
            returned = [p for p in done if p.is_waiting]
            if returned:
                messages.error(request, gettext("Some receivers were not paid. The accountant can correct them and send them again."))
                return redirect(returned[0])
            total = sum(released[p.pk] for p in done)
            messages.success(request, gettext("{0} payment{1} approved: {2} {3:,.0f} released to the receivers' accounts.").format(len(done), 's' if len(done) != 1 else '', done[0].payroll.currency, total))
            return redirect(reverse("approvals") + "?tab=approved")
    for p in payments:
        p.line_list = [line for line in p.lines.all() if line.state == PaymentLine.State.UNPAID]
        p.by_snippe = [line for line in p.line_list if line.via_snippe]
        p.by_hand = [line for line in p.line_list if not line.via_snippe]
    return render(request, "payroll/payment_confirm.html", {
        "token": token, "payments": payments, "groups": group_by_payroll(payments), "ids": ids,
        "total": sum(p.due for p in payments), "transfers": sum(len(p.by_snippe) for p in payments),
        "snippe_test": not snippe.is_live(), "currency": payments[0].payroll.currency,
        "sent_to": masked_phone(token.sent_to), "console": not delivers_for_real(),
        "live": token.is_live, "code_error": code_error,
    })


@login_required
def payment_approvals(request):
    """Payroll payment approvals live on the one Approvals page now."""
    tab = request.GET.get("tab", "")
    return redirect(reverse("approvals") + "?kind=payment" + (f"&tab={tab}" if tab in ("approved", "cancelled") else ""))
