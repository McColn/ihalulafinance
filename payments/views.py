import json
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.exports import table_response
from core.decorators import perm_required
from core.models import CompanySettings
from employees import ranks
from finance import collect

from . import payouts, snippe
from . import services as flow
from .forms import (ApproveForm, CancelForm, ForwardForm, PrepareForm, ReceiptForm, ReleaseForm, RequestForm)
from .models import PaymentRequest, RequestStep
from budgets.services import request_view as budget_view
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy

Status = PaymentRequest.Status

BOXES = {
    "all": (gettext_lazy("All"), "layers"),
    "inbox": (gettext_lazy("Waiting for me"), "inbox"),
    "mine": (gettext_lazy("Sent by me"), "send"),
    "involved": ("I took part", "users"),
    "receipts": (gettext_lazy("Receipts to upload"), "receipt"),
}


def _box_query(user, box):
    qs = PaymentRequest.objects.select_related("requested_by", "requested_by__department", "holder")
    if box == "inbox":
        return qs.filter(holder_id__in=ranks.desk_ids(user), status=Status.IN_REVIEW)
    if box == "mine":
        return qs.filter(requested_by=user)
    if box == "involved":
        return qs.filter(participants=user).exclude(requested_by=user)
    if box == "receipts":
        return flow.receipts_missing(user).select_related("requested_by", "requested_by__department", "holder")
    # Everything this person may see: their own and those they were tagged on
    # (or every request, with "see all requests").
    return flow.visible_to(user).select_related("requested_by", "requested_by__department", "holder")


def _new_form(user, data=None, files=None):
    form = RequestForm(data, files, user=user)
    form.fields["amount"].label = gettext("Amount ({0})").format(CompanySettings.load().currency)
    return form


@login_required
def request_list(request, box="all", form=None):
    user = request.user
    qs = _box_query(user, box)
    q = request.GET.get("q", "").strip()
    if q:
        number = q.upper().replace("DKZ-", "").split("-")[-1]
        cond = Q(title__icontains=q) | Q(payee__icontains=q) | Q(purpose__icontains=q)
        if number.isdigit():
            cond |= Q(pk=int(number))
        qs = qs.filter(cond)
    status = request.GET.get("status", "")
    if status in Status.values:
        qs = qs.filter(status=status)
    if request.GET.get("export") == "xlsx":
        return table_response(CompanySettings.load(), gettext("Payment requests"), [
            (gettext("Number"), 14), (gettext("Date"), 13), (gettext("Subject"), 34), (gettext("Requested by"), 22),
            (gettext("Pay to"), 22), (gettext("Currency"), 9), (gettext("Amount"), 16), (gettext("Status"), 18)],
            [(r.number, timezone.localtime(r.created_at).date(), r.title, r.requested_by.full_name, r.payee,
              r.currency, r.amount, r.get_status_display()) for r in qs.distinct()], "payment-requests")
    rows = list(qs.distinct()[:300])

    mine_open = PaymentRequest.objects.filter(requested_by=user, status__in=[Status.IN_REVIEW, Status.APPROVED])
    waiting = PaymentRequest.objects.filter(holder_id__in=ranks.desk_ids(user), status=Status.IN_REVIEW)
    today = timezone.localdate()
    paid_month = PaymentRequest.objects.filter(requested_by=user, status=Status.PAID,
                                               paid_on__year=today.year, paid_on__month=today.month)
    currency = CompanySettings.load().currency
    stats = [
        {"label": gettext("Waiting for me"), "value": waiting.count(), "icon": "inbox", "tone": "amber",
         "note": f"{currency} {waiting.aggregate(s=Sum('amount'))['s'] or 0:,.0f} to decide"},
        {"label": gettext("My open requests"), "value": mine_open.count(), "icon": "send", "tone": "blue",
         "note": gettext("under review or awaiting payment")},
        {"label": gettext("Paid to my requests"), "value": paid_month.count(), "icon": "banknote", "tone": "green",
         "note": gettext("this month · {0} {1:,.0f}").format(currency, paid_month.aggregate(s=Sum('amount'))['s'] or 0)},
    ]
    missing = flow.receipts_missing(user).count()
    counts = {"all": flow.visible_to(user).count(), "inbox": waiting.count(), "receipts": missing}
    # "Receipts to upload" only shows while one is missing (or while you are on it).
    tabs = [{"box": b, "label": label, "icon": icon, "url": "request_list" if b == "all" else f"request_{b}",
             "count": counts.get(b), "alert": b == "receipts"} for b, (label, icon) in BOXES.items()
            if b != "receipts" or missing or box == "receipts"]
    return render(request, "payments/request_list.html", {
        "rows": rows, "box": box, "tabs": tabs, "stats": stats, "q": q, "status": status,
        "statuses": Status.choices, "box_icon": BOXES[box][1], "today": today,
        "form": form or _new_form(user), "open_new": form is not None or request.GET.get("new") == "1",
        "receipts_missing": missing,
    })


@login_required
def request_new(request):
    """The form lives in a popup on the list; a GET just opens that popup."""
    if request.method != "POST":
        return redirect(reverse("request_list") + "?new=1")
    form = _new_form(request.user, request.POST, request.FILES)
    if form.is_valid():
        req = form.save(commit=False)
        req.currency = CompanySettings.load().currency
        try:
            flow.submit(req, request.user, form.cleaned_data["send_to"], attachment=form.cleaned_data["attachment"])
        except flow.OverBudget as error:
            form.add_error("budget_line" if "budget_line" in form.fields else None, str(error))
        except flow.NotAllowed as error:
            form.add_error("send_to", str(error))
        else:
            messages.success(request, gettext("{0} was sent to {1}. You will be notified as it moves.").format(req.number, form.cleaned_data['send_to'].full_name))
            return redirect(req)
    return request_list(request, box="all", form=form)


def _get_visible(request, pk):
    req = get_object_or_404(PaymentRequest.objects.select_related(
        "requested_by", "requested_by__department", "holder", "approved_by", "paid_by"), pk=pk)
    if not flow.can_see(request.user, req):
        raise Http404(gettext("No such request."))
    return req


@login_required
def request_detail(request, pk, forms=None):
    req = _get_visible(request, pk)
    user = request.user
    steps = list(req.steps.select_related("author", "author__department", "to_user", "acting_for",
                                          "to_acting_for"))
    forms = forms or {}
    ctx = {
        "req": req, "steps": steps, "stages": flow.stages(req, steps),
        # "Forward" is one rank up while under review, or to a fellow payment officer once approved.
        "can_forward": flow.can_forward(user, req) or (req.status == Status.APPROVED
                                                        and flow.can_pass_payment(user, req)),
        "can_approve": flow.can_approve(user, req), "covering": flow.acting_for(user, req),
        "can_cancel": flow.can_cancel(user, req), "can_prepare": flow.can_prepare(user, req),
        "can_release": flow.can_release(user, req),
        "is_holder": flow.is_holder(user, req),
        "code_sent": flow.live_code(user, req) is not None if flow.can_release(user, req) else False,
        "expense": req.expenses.first() if req.status == Status.PAID else None,
        "open_panel": forms.get("open", ""),
        "can_upload_receipt": flow.can_upload_receipt(user, req),
        "receipt_steps": [s for s in steps if s.action == RequestStep.Action.RECEIPT],
        "budget": budget_view(req),
        "payout": req.payouts.first(), "can_check_payout": user.has_perm(flow.PAY_PERM),
    }
    if ctx["can_forward"]:
        ctx["forward_form"] = forms.get("forward") or ForwardForm(user=user, req=req)
    if ctx["can_approve"]:
        ctx["approve_form"] = forms.get("approve") or ApproveForm(user=user)
    if ctx["can_cancel"]:
        ctx["cancel_form"] = forms.get("cancel") or CancelForm()
    if ctx["can_prepare"]:
        ctx["prepare_form"] = forms.get("prepare") or PrepareForm(req=req)
    if ctx["can_upload_receipt"]:
        ctx["receipt_form"] = forms.get("receipt") or ReceiptForm()
    if ctx["can_release"]:
        ctx["release_form"] = forms.get("release") or ReleaseForm(initial={} if settings.PAYMENT_OTP else {"code": flow.fingerprint(req)})
    return render(request, "payments/request_detail.html", ctx)


@require_POST
@login_required
def request_act(request, pk, action):
    req = _get_visible(request, pk)
    user = request.user
    form_class = {"forward": ForwardForm, "approve": ApproveForm, "cancel": CancelForm, "prepare": PrepareForm,
                  "release": ReleaseForm, "receipt": ReceiptForm}.get(action)
    if form_class is None:
        raise Http404
    kwargs = {"approve": {"user": user}, "forward": {"user": user, "req": req}, "prepare": {"req": req}}.get(action, {})
    form = form_class(request.POST, request.FILES, **kwargs)
    if form.is_valid():
        d = form.cleaned_data
        try:
            if action == "forward":
                flow.forward(req, user, d["send_to"], d["note"], d["attachment"])
                messages.success(request, gettext("{0} was forwarded to {1}.").format(req.number, d['send_to'].full_name))
            elif action == "approve":
                flow.approve(req, user, d["payer"], d["note"], d["attachment"])
                messages.success(request, gettext("{0} approved and sent to {1}, who completes the payment.").format(req.number, d['payer'].full_name))
            elif action == "cancel":
                flow.cancel(req, user, d["reason"])
                messages.success(request, gettext("{0} was cancelled. Everyone involved has been notified.").format(req.number))
            elif action == "prepare":
                flow.prepare(req, user, d["method"], d["institution"], d["account_name"], d["account_number"],
                             d["reference"], d["note"], d["attachment"], d["receipt_required"], d["via_snippe"])
                return request_code(request, pk)  # straight on: the code goes to the accountant
            elif action == "receipt":
                flow.upload_receipt(req, user, d["receipt"], d["note"])
                messages.success(request, gettext("Receipt for {0} uploaded. Thank you! It was also sent to the documents filing queue, to be put in a folder.").format(req.number))
            else:
                paid = flow.release(req, user, d["code"], d["note"])
                if paid.status == Status.PAID:
                    messages.success(request, gettext("{0} paid: {1} {2:,.0f} recorded in expenses.").format(req.number, req.currency, req.amount))
                elif paid.status == Status.SENDING:
                    messages.info(request, gettext("{0}: Snippe is sending the money. It shows as paid once the money arrives; do not pay it again.").format(req.number))
                else:
                    messages.error(request, gettext("{0} was not paid: {1}").format(req.number, paid.payouts.first().problem))
        except flow.NotAllowed as error:
            messages.error(request, str(error))
            if action == "release" and settings.PAYMENT_OTP and not _next(request, None):
                # Wrong or expired code on the request page: say so right under the code box.
                form.add_error("code", str(error))
                return request_detail(request, pk, forms={action: form, "open": action})
        return redirect(_next(request, req))
    if _next(request, None):  # sent from the Approvals page: report the problem there
        messages.error(request, " ".join(str(e) for errs in form.errors.values() for e in errs))
        return redirect(_next(request, req))
    return request_detail(request, pk, forms={action: form, "open": action})


def _next(request, req):
    target = request.POST.get("next", "")
    if target.startswith("/") and not target.startswith("//"):
        return target
    return req.get_absolute_url() if req is not None else None


@require_POST
@login_required
def request_code(request, pk):
    """Send the accountant the SMS code that completes the payment."""
    req = _get_visible(request, pk)
    if not settings.PAYMENT_OTP:
        req.refresh_from_db()
        messages.info(request, gettext("Check the details of {0}, then press Pay.").format(req.number))
        fee = payouts.fee_note(req) if req.via_snippe else ""
        if fee:
            messages.info(request, fee)
        return redirect(req.get_absolute_url() + "#act")
    try:
        token = flow.send_payment_code(req, request.user)
    except flow.NotAllowed as error:
        messages.error(request, str(error))
    else:
        from core.sms import delivers_for_real
        from core.tokens import masked_phone
        where = f"to {masked_phone(token.sent_to)}" if delivers_for_real() else "to the server console (SMS is not connected yet)"
        messages.info(request, gettext("A payment code for {0} was sent {1}. It works once, for a few minutes.").format(req.number, where))
        fee = payouts.fee_note(req) if req.via_snippe else ""
        if fee:
            messages.info(request, fee)
    target = _next(request, req)
    return redirect(target + ("" if "#" in target else "#act"))


@login_required
def request_payout(request, pk):
    """How is Snippe doing? The page asks by itself (GET, only looks); the button (POST) also
    repeats a payment Snippe never received, with the same key, so it cannot be paid twice."""
    req = _get_visible(request, pk)
    if not request.user.has_perm(flow.PAY_PERM):
        raise Http404
    payout, error = req.payouts.first(), ""
    recent = payout is not None and payout.checked_at and timezone.now() - payout.checked_at < timedelta(seconds=4)
    if payout is not None and not recent and (payout.is_open or request.method == "POST"):
        try:
            payout = payouts.check(payout, resend=request.method == "POST")
        except snippe.SnippeError as problem:
            error = str(problem)
    req.refresh_from_db()
    if request.method != "POST":
        return JsonResponse({"status": req.status})
    if error:
        messages.error(request, error)
    elif payout is not None:
        messages.info(request, gettext("Snippe: {0}").format(payout.get_status_display()))
    return redirect(req)


@csrf_exempt
@require_POST
def snippe_webhook(request):
    """Snippe tells us how a payout or a collection ended. Only messages signed with our secret are read."""
    if not snippe.signed_by_snippe(request.body, request.headers.get("X-Webhook-Timestamp", ""),
                                   request.headers.get("X-Webhook-Signature", "")):
        return HttpResponse("Invalid signature", status=400, content_type="text/plain")
    try:
        event = json.loads(request.body)
    except ValueError:
        event = None
    if isinstance(event, dict):
        payouts.receive(event) or collect.receive(event)
    return HttpResponse("OK", content_type="text/plain")  # also for payouts made elsewhere: nothing to retry


@login_required
def step_attachment(request, pk):
    """Attachments are only served to people who may see the request."""
    step = get_object_or_404(RequestStep.objects.select_related("request"), pk=pk)
    if not step.attachment or not flow.can_see(request.user, step.request):
        raise Http404
    return FileResponse(step.attachment.open("rb"), as_attachment=request.GET.get("view") != "1",
                        filename=step.attachment_name)


@perm_required("payments.process_payment")
def payment_queue(request):
    """Every approved request waiting to be paid (those tagged to you first), and the paid ones."""
    tab = request.GET.get("tab") if request.GET.get("tab") in ("paid", "payroll") else "waiting"
    user = request.user
    base = PaymentRequest.objects.select_related("requested_by", "requested_by__department", "approved_by",
                                                 "holder", "paid_by")
    waiting = sorted(base.filter(status=Status.APPROVED).order_by("approved_at"),
                     key=lambda r: r.holder_id != user.pk)
    ready = list(base.filter(status=Status.READY).order_by("prepared_at"))
    sending = list(base.filter(status=Status.SENDING))
    paid = base.filter(status=Status.PAID).order_by("-paid_on", "-pk")
    today = timezone.localdate()
    paid_month = paid.filter(paid_on__year=today.year, paid_on__month=today.month)
    currency = CompanySettings.load().currency
    stats = [
        {"label": gettext("To pay"), "value": len(waiting) + len(ready), "icon": "clock", "tone": "amber", "plain": True,
         "note": f"{sum(r.amount for r in [*waiting, *ready]):,.0f} {currency} approved"},
        {"label": gettext("Tagged to me"), "value": sum(1 for r in waiting if r.holder_id == user.pk),
         "icon": "inbox", "tone": "blue", "plain": True, "note": gettext("you were asked to pay these")},
        {"label": gettext("Paid this month"), "value": paid_month.aggregate(s=Sum("amount"))["s"] or 0, "icon": "banknote",
         "tone": "green", "note": gettext("{0} payment{1}").format(paid_month.count(), 's' if paid_month.count() != 1 else '')},
    ]
    # Payroll payments: net salaries and each deduction's total, from approved payrolls.
    from payroll.models import PayrollPayment
    from payroll.payment_views import group_by_payroll
    payroll_open = list(PayrollPayment.objects.exclude(status=PayrollPayment.Status.PAID)
                        .select_related("payroll", "initiated_by").order_by("payroll__year", "payroll__month",
                                                                            "position"))
    payroll_to_do = [p for p in payroll_open if p.is_waiting]
    stats.insert(1, {"label": gettext("Payroll payments to initiate"), "value": len(payroll_to_do), "icon": "wallet",
                     "tone": "violet", "plain": True,
                     "note": gettext("{0:,.0f} {1} · {2} awaiting final approval").format(sum((p.due for p in payroll_to_do)), currency, sum(1 for p in payroll_open if p.is_pending))})
    payroll_paid = (PayrollPayment.objects.filter(status=PayrollPayment.Status.PAID)
                    .select_related("payroll", "approved_by", "initiated_by").order_by("-approved_at")[:300])
    if request.GET.get("export") == "xlsx":
        if tab == "payroll":
            return table_response(CompanySettings.load(), gettext("Payroll payments"), [
                (gettext("Payroll"), 20), (gettext("Payment"), 34), (gettext("Amount"), 18), (gettext("Status"), 20)],
                [(x.payroll.label, x.title, x.amount, x.get_status_display()) for x in [*payroll_open, *payroll_paid]],
                "payroll-payments")
        items = paid if tab == "paid" else [*waiting, *ready, *sending]
        return table_response(CompanySettings.load(), gettext("Payments made") if tab == "paid" else gettext("Payments to make"), [
            (gettext("Number"), 14), (gettext("Subject"), 34), (gettext("Requested by"), 22), (gettext("Pay to"), 22),
            (gettext("Amount"), 16), (gettext("Paid on"), 13), (gettext("Reference"), 18), (gettext("Status"), 18)],
            [(r.number, r.title, r.requested_by.full_name, r.payee, r.amount, r.paid_on, r.payment_reference,
              r.get_status_display()) for r in items], f"payments-{tab}")
    return render(request, "payments/payment_queue.html", {
        "tab": tab, "waiting": waiting, "paid": paid[:300], "stats": stats, "today": today,
        "payroll_groups": group_by_payroll(payroll_open), "payroll_to_do": len(payroll_to_do),
        "payroll_paid": payroll_paid, "ready": ready, "ready_count": len(ready), "sending": sending,
    })
