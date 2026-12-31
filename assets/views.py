from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, ProtectedError, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.exports import table_response
from core.models import CompanySettings
from core.decorators import perm_required
from employees.models import Department, Employee

from . import register
from . import services as flow
from .forms import AssetForm, AssignForm, CategoryForm, DisposeForm, MaintenanceForm, ReturnForm, StatusForm
from .models import Asset, AssetCategory, Maintenance
from django.utils.translation import gettext

PER_PAGE = 25
Status = Asset.Status


def _datalists():
    """Values already used, offered while typing."""
    base = Asset.objects.all()
    pick = lambda f: sorted({v for v in base.exclude(**{f: ""}).values_list(f, flat=True)})[:200]
    return {"locations": pick("location"), "brands": pick("brand"), "suppliers": pick("supplier")}


# ================================================================ the register
@perm_required("assets.view_asset")
def asset_list(request):
    f = register.read_filters(request.GET)
    base = Asset.objects.select_related("category", "department", "assigned_to")
    qs = register.apply(base, f).order_by("tag")
    if request.GET.get("export") == "xlsx":
        return _export(request, f, list(qs))
    page = Paginator(qs, PER_PAGE).get_page(request.GET.get("page"))

    active = list(base.exclude(status=Status.DISPOSED))
    cost, value, valued = register.totals(active)
    today = timezone.localdate()
    due = flow.maintenance_due().count()
    stats = [
        {"label": gettext("Assets in the register"), "value": len(active), "icon": "box", "tone": "indigo",
         "note": f"{sum(1 for a in active if a.status == Status.IN_USE)} in use · "
                 f"{sum(1 for a in active if a.status == Status.IN_STORE)} in store"},
        {"label": gettext("Book value"), "value": value, "money": True, "icon": "wallet", "tone": "green",
         "note": f"of {valued} valued · cost {cost:,.0f}" if valued else gettext("add costs to see the value")},
        {"label": gettext("Under repair"), "value": sum(1 for a in active if a.status == Status.REPAIR), "icon": "tool",
         "tone": "amber", "note": "lost or stolen: " + str(sum(1 for a in active if a.status == Status.LOST)),
         "url": "?status=repair"},
        {"label": gettext("Need attention"), "value": due + flow.expiring().count(), "icon": "alert", "tone": "rose",
         "note": f"{due} service{'s' if due != 1 else ''} due · warranty / insurance ending",
         "url": reverse("maintenance_list")},
    ]
    categories = AssetCategory.objects.annotate(n=Count("assets")).order_by("name")
    return render(request, "assets/asset_list.html", {
        "page": page, "f": f, "stats": stats, "filter_count": register.active_count(f),
        "categories": categories, "statuses": Status.choices, "conditions": Asset.Condition.choices,
        "departments": Department.objects.order_by("name"),
        "holders": Employee.objects.filter(assets__isnull=False).distinct().order_by("first_name", "last_name"),
        "attention": register.ATTENTION.items(), "today": today,
        "can_add": request.user.has_perm("assets.add_asset"), "has_categories": categories.exists(),
    })


def _export(request, f, assets):
    labels = {"q": f"“{f['q']}”" if f["q"] else "", "status": dict(Status.choices).get(f["status"], ""),
              "condition": dict(Asset.Condition.choices).get(f["condition"], ""),
              "attention": register.ATTENTION.get(f["attention"], ""),
              "category": str(AssetCategory.objects.filter(pk=f["category"]).first() or "") if f["category"].isdigit() else "",
              "department": str(Department.objects.filter(pk=f["department"]).first() or "") if f["department"].isdigit() else "",
              "holder": gettext("No holder") if f["holder"] == "none" else (
                  getattr(Employee.objects.filter(pk=f["holder"]).first(), "full_name", "") if f["holder"].isdigit() else "")}
    return register.workbook(assets, register.describe(f, labels))


@login_required
def my_assets(request):
    assets = list(flow.held_by(request.user).order_by("category__name", "tag"))
    return render(request, "assets/my_assets.html", {"assets": assets})


# ================================================================ one asset
def _get(request, pk):
    asset = get_object_or_404(Asset.objects.select_related("category", "department", "assigned_to", "created_by",
                                                           "purchase_expense", "disposal_income"), pk=pk)
    if not flow.can_view(request.user, asset):
        raise PermissionDenied
    return asset


def asset_detail(request, pk, forms=None):
    if not request.user.is_authenticated:
        return redirect(f"{reverse('login')}?next={request.path}")
    asset = _get(request, pk)
    forms, user = forms or {}, request.user
    manage = flow.can_manage(user)
    ctx = {
        "asset": asset, "events": asset.events.select_related("user", "person")[:60],
        "maintenance": asset.maintenance.select_related("expense", "created_by"),
        "maintenance_total": asset.maintenance.aggregate(t=Sum("cost"))["t"],
        "schedule": asset.schedule(), "can_manage": manage,
        "open": forms.get("open") or (request.GET.get("open") if request.GET.get("open") in ACTIONS else ""),
        "can_edit": user.has_perm("assets.change_asset"), "can_delete": user.has_perm("assets.delete_asset"),
        "soon": flow.SOON_DAYS, **_datalists(),
    }
    if manage:
        ctx.update(
            assign_form=forms.get("assign") or AssignForm(initial={"location": asset.location}),
            return_form=forms.get("return") or ReturnForm(initial={"condition": asset.condition,
                                                                   "location": asset.location}),
            status_form=forms.get("status") or StatusForm(initial={"status": asset.status}),
            maintenance_form=forms.get("maintenance") or MaintenanceForm(),
            dispose_form=forms.get("dispose") or DisposeForm(),
        )
    return render(request, "assets/asset_detail.html", ctx)


@perm_required("assets.add_asset")
def asset_add(request):
    if not AssetCategory.objects.exists():
        messages.info(request, gettext("Create an asset category first (e.g. IT equipment), then add assets."))
        return redirect("asset_categories")
    initial = {}
    copy = request.GET.get("copy")
    if copy and copy.isdigit():  # "Duplicate": same model, new serial number
        src = Asset.objects.filter(pk=copy).first()
        if src:
            initial = {f: getattr(src, f) for f in ("name", "brand", "model_name", "condition", "description",
                                                    "department", "location", "purchase_date", "supplier",
                                                    "invoice_number", "purchase_cost", "depreciation",
                                                    "useful_life_years", "depreciation_rate", "salvage_value",
                                                    "warranty_expires", "insurer", "insurance_policy",
                                                    "insurance_expires", "next_service")}
            initial["category"] = src.category_id
            initial["department"] = src.department_id
    form = AssetForm(request.POST or None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        asset = flow.create(form.save(commit=False), request.user, form.cleaned_data.get("record_purchase"))
        messages.success(request, gettext("{0} “{1}” was added to the register.").format(asset.tag, asset.name)
                         + (gettext(" Its purchase was recorded in expenses.") if asset.purchase_expense_id else ""))
        if request.POST.get("another"):
            return redirect(f"{reverse('asset_add')}?copy={asset.pk}")
        return redirect(asset)
    return render(request, "assets/asset_form.html", {"form": form, "asset": None, "copy": bool(initial),
                                                      "life_by_category": _lives(), **_datalists()})


def _lives():
    return {c.pk: c.useful_life_years for c in AssetCategory.objects.exclude(useful_life_years=None)}


@perm_required("assets.change_asset")
def asset_edit(request, pk):
    asset = _get(request, pk)
    form = AssetForm(request.POST or None, request.FILES or None, instance=asset)
    if request.method == "POST" and form.is_valid():
        changed = [str(form.fields[n].label or n).lower() for n in form.changed_data if n in form.fields
                   and n != "record_purchase"]
        if request.POST.get("remove_photo") and not request.FILES.get("photo"):
            form.instance.photo = ""
            changed.append("photo removed")
        if not form.instance.tag:
            form.instance.tag = asset.tag
        flow.update(form.save(commit=False), request.user, changed, form.cleaned_data.get("record_purchase"))
        messages.success(request, gettext("{0} was updated.").format(asset.tag))
        return redirect(asset)
    return render(request, "assets/asset_form.html", {"form": form, "asset": asset, "life_by_category": _lives(),
                                                      **_datalists()})


@require_POST
@perm_required("assets.delete_asset")
def asset_delete(request, pk):
    asset = _get(request, pk)
    label = f"{asset.tag} “{asset.name}”"
    asset.delete()
    messages.success(request, gettext("{0} was deleted from the register. Money already recorded in the cash flow stays.").format(label))
    return redirect("asset_list")


ACTIONS = {"assign": AssignForm, "return": ReturnForm, "status": StatusForm, "maintenance": MaintenanceForm,
           "dispose": DisposeForm, "restore": None}


@require_POST
@perm_required("assets.change_asset")
def asset_act(request, pk, action):
    asset = _get(request, pk)
    if action not in ACTIONS:
        raise Http404
    user = request.user
    form = ACTIONS[action](request.POST, request.FILES) if ACTIONS[action] else None
    if form is not None and not form.is_valid():
        messages.error(request, gettext("Please correct the highlighted fields."))
        return asset_detail(request, pk, forms={action: form, "open": action})
    d = form.cleaned_data if form is not None else {}
    try:
        if action == "assign":
            flow.assign(asset, user, d["person"], d["department"], d["location"], d["on"], d["note"])
            messages.success(request, gettext("{0} is now with {1}.").format(asset.tag, d['person'].full_name))
        elif action == "return":
            holder = asset.assigned_to
            flow.return_asset(asset, user, d["condition"], d["location"], d["note"])
            messages.success(request, gettext("{0} was returned by {1}.").format(asset.tag, holder.full_name if holder else 'its holder'))
        elif action == "status":
            flow.set_status(asset, user, d["status"], d["note"])
            messages.success(request, gettext("{0} is now “{1}”.").format(asset.tag, asset.get_status_display()))
        elif action == "maintenance":
            record = flow.add_maintenance(asset, user, form.save(commit=False), d["record_expense"], d["status_after"])
            messages.success(request, f"{record.get_kind_display()} of {asset.tag} recorded"
                             + (gettext(" and its cost added to expenses.") if record.expense_id else "."))
        elif action == "dispose":
            flow.dispose(asset, user, d["on"], d["method"], d["amount"], d["note"], d["record_income"])
            messages.success(request, gettext("{0} was disposed of").format(asset.tag)
                             + (gettext(" and the amount recorded as money in.") if asset.disposal_income_id else "."))
        else:
            flow.restore(asset, user, request.POST.get("note", "").strip())
            messages.success(request, gettext("{0} is back in the register (in store).").format(asset.tag))
    except flow.NotAllowed as error:
        messages.error(request, str(error))
        if form is not None:
            return asset_detail(request, pk, forms={action: form, "open": action})
    return redirect(asset)


# ================================================================ maintenance
@perm_required("assets.view_asset")
def maintenance_list(request):
    tab = request.GET.get("tab") if request.GET.get("tab") in ("history", "cover") else "due"
    today = timezone.localdate()
    due = list(flow.maintenance_due())
    cover = list(flow.expiring().select_related("category", "assigned_to").order_by("warranty_expires"))
    history = Maintenance.objects.select_related("asset", "asset__category", "expense", "created_by")
    year_cost = history.filter(date__year=today.year).aggregate(t=Sum("cost"))["t"] or 0
    if request.GET.get("export") == "xlsx":
        company = CompanySettings.load()
        if tab == "history":
            return table_response(company, gettext("Maintenance history"), [
                (gettext("Date"), 13), (gettext("Tag"), 12), (gettext("Asset"), 26), (gettext("Kind"), 16),
                (gettext("Description"), 36), (gettext("Done by"), 20), (gettext("Cost"), 15)],
                [(m.date, m.asset.tag, m.asset.name, m.get_kind_display(), m.description, m.vendor, m.cost)
                 for m in history], "maintenance-history")
        if tab == "cover":
            return table_response(company, gettext("Warranty and insurance"), [
                (gettext("Tag"), 12), (gettext("Asset"), 30), (gettext("Warranty ends"), 16), (gettext("Insurance ends"), 16)],
                [(a.tag, a.name, a.warranty_expires, a.insurance_expires) for a in cover], "asset-cover")
        return table_response(company, gettext("Services due"), [
            (gettext("Tag"), 12), (gettext("Asset"), 30), (gettext("Next service due"), 18), (gettext("Holder"), 26)],
            [(a.tag, a.name, a.next_service, a.assigned_to.full_name if a.assigned_to else "") for a in due],
            "services-due")
    page = Paginator(history, PER_PAGE).get_page(request.GET.get("page"))
    stats = [
        {"label": gettext("Overdue services"), "value": sum(1 for a in due if a.next_service < today), "icon": "alert",
         "tone": "rose", "note": gettext("past their due date")},
        {"label": gettext("Due in {0} days").format(flow.SOON_DAYS), "value": sum(1 for a in due if a.next_service >= today),
         "icon": "calendar", "tone": "amber", "note": gettext("plan them now")},
        {"label": gettext("Warranty / insurance"), "value": len(cover), "icon": "shield", "tone": "violet",
         "note": gettext("ending soon or just ended")},
        {"label": gettext("Spent in {0}").format(today.year), "value": year_cost, "money": True, "icon": "tool", "tone": "teal",
         "note": gettext("{0} jobs this year").format(history.filter(date__year=today.year).count())},
    ]
    return render(request, "assets/maintenance_list.html", {
        "tab": tab, "due": due, "cover": cover, "page": page, "stats": stats, "today": today,
        "soon": flow.SOON_DAYS, "can_manage": flow.can_manage(request.user),
    })


# ================================================================ categories
@perm_required("assets.manage_asset_categories")
def asset_categories(request):
    editing = None
    if request.GET.get("edit", "").isdigit():
        editing = get_object_or_404(AssetCategory, pk=request.GET["edit"])
    form = CategoryForm(request.POST or None, instance=editing)
    if request.method == "POST" and form.is_valid():
        category = form.save()
        messages.success(request, gettext("Category “{0}” {1}.").format(category.name, 'updated' if editing else 'added'))
        return redirect("asset_categories")
    categories = AssetCategory.objects.annotate(n=Count("assets")).order_by("name")
    return render(request, "assets/categories.html", {"form": form, "editing": editing, "categories": categories})


@require_POST
@perm_required("assets.manage_asset_categories")
def asset_category_delete(request, pk):
    category = get_object_or_404(AssetCategory, pk=pk)
    try:
        category.delete()
        messages.success(request, gettext("Category “{0}” was deleted.").format(category.name))
    except ProtectedError:
        messages.error(request, gettext("“{0}” still has assets. Move them to another category first.").format(category.name))
    return redirect("asset_categories")


