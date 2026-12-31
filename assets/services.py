"""What can happen to an asset, each step written to its history (AssetEvent)."""
import re
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.notify import notify

from .models import Asset, AssetEvent, Maintenance
from django.utils.translation import gettext

Status, Kind = Asset.Status, AssetEvent.Kind
SOON_DAYS = 30  # warranties, insurance and services due within this many days are flagged


class NotAllowed(Exception):
    pass


def _money(amount):
    from core.models import CompanySettings
    return f"{CompanySettings.load().currency} {amount:,.0f}"


# ------------------------------------------------------------------ permissions
def can_view(user, asset=None):
    if user.has_perm("assets.view_asset"):
        return True
    return asset is not None and asset.assigned_to_id == user.pk


def can_manage(user):
    return user.has_perm("assets.change_asset")


# ------------------------------------------------------------------ numbering
def next_tag(category):
    """The next free tag in the category: IT-0001, IT-0002…"""
    prefix = (category.code or "AST").upper()
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    numbers = [int(m.group(1)) for m in (pattern.match(t) for t in
                                         Asset.objects.filter(tag__startswith=f"{prefix}-").values_list("tag", flat=True))
               if m]
    n = max(numbers, default=0) + 1
    while Asset.objects.filter(tag=f"{prefix}-{n:04d}").exists():
        n += 1
    return f"{prefix}-{n:04d}"


def log(asset, kind, user, note="", person=None):
    return AssetEvent.objects.create(asset=asset, kind=kind, user=user, note=note, person=person)


# ------------------------------------------------------------------ cash flow links
def _expense(day, category, title, payee, amount, notes, user):
    from finance.models import Expense
    return Expense.objects.create(date=day, category=category, source=Expense.Source.GENERAL, title=title[:160],
                                  payee=payee[:120], amount=amount, notes=notes, created_by=user)


def record_purchase(asset, user):
    if asset.purchase_cost is None or asset.purchase_cost <= 0:
        raise NotAllowed(gettext("Enter the purchase cost to record it in expenses."))
    if asset.purchase_expense_id:
        return asset.purchase_expense
    expense = _expense(asset.purchase_date or timezone.localdate(), "equipment", f"Purchase of {asset.tag} · {asset.name}",
                       asset.supplier, asset.purchase_cost,
                       " · ".join(x for x in (asset.invoice_number and f"Invoice {asset.invoice_number}",
                                              "Recorded from the asset register") if x), user)
    asset.purchase_expense = expense
    asset.save(update_fields=["purchase_expense", "updated_at"])
    return expense


# ------------------------------------------------------------------ adding and editing
@transaction.atomic
def create(asset, user, record_expense=False):
    if not asset.tag:
        asset.tag = next_tag(asset.category)
    asset.created_by = user
    if asset.assigned_to_id:
        asset.status = Status.IN_USE
        asset.assigned_on = asset.assigned_on or timezone.localdate()
    asset.save()
    log(asset, Kind.CREATED, user, f"{asset.get_status_display()}"
        f"{' · ' + asset.location if asset.location else ''}")
    if asset.assigned_to_id:
        log(asset, Kind.ASSIGNED, user, "Assigned when added.", person=asset.assigned_to)
        _tell_holder(asset, user)
    if record_expense:
        record_purchase(asset, user)
    return asset


def update(asset, user, changed, record_expense=False):
    """Save an edit; the fields that changed are written to the history."""
    with transaction.atomic():
        asset.save()
        if changed:
            log(asset, Kind.EDITED, user, "Changed: " + ", ".join(changed) + ".")
        if record_expense:
            record_purchase(asset, user)
    return asset


# ------------------------------------------------------------------ who has it
def _tell_holder(asset, user):
    if asset.assigned_to_id and asset.assigned_to_id != user.pk:
        notify([asset.assigned_to], f"{user.full_name} assigned you {asset.tag} “{asset.name}”. "
                                    "You are responsible for it until you hand it back.",
               asset.get_absolute_url(), user, icon="box", tone="green")


def assign(asset, user, person, department=None, location="", on=None, note=""):
    if asset.status == Status.DISPOSED:
        raise NotAllowed(gettext("A disposed asset cannot be assigned."))
    if person is None:
        raise NotAllowed(gettext("Choose who receives it."))
    if not person.is_active:
        raise NotAllowed(gettext("{0} is not an active employee.").format(person.full_name))
    previous = asset.assigned_to
    with transaction.atomic():
        if previous and previous.pk != person.pk:
            log(asset, Kind.RETURNED, user, f"Handed over to {person.full_name}.", person=previous)
        asset.assigned_to, asset.assigned_on = person, on or timezone.localdate()
        asset.department = department or person.department or asset.department
        if location:
            asset.location = location
        asset.status = Status.IN_USE
        asset.save()
        log(asset, Kind.ASSIGNED, user, note, person=person)
    _tell_holder(asset, user)
    if previous and previous.pk not in (person.pk, user.pk):
        notify([previous], f"{asset.tag} “{asset.name}” was handed over from you to {person.full_name}.",
               asset.get_absolute_url(), user, icon="box", tone="blue")
    return asset


def return_asset(asset, user, condition="", location="", note=""):
    holder = asset.assigned_to
    if holder is None:
        raise NotAllowed(gettext("Nobody holds this asset."))
    with transaction.atomic():
        asset.assigned_to, asset.assigned_on = None, None
        if condition:
            asset.condition = condition
        if location:
            asset.location = location
        if asset.status == Status.IN_USE:
            asset.status = Status.IN_STORE
        asset.save()
        bits = [f"Condition: {asset.get_condition_display()}"] + ([note] if note else [])
        log(asset, Kind.RETURNED, user, ". ".join(bits) + ".", person=holder)
    if holder.pk != user.pk:
        notify([holder], f"{asset.tag} “{asset.name}” was returned and is no longer in your name.",
               asset.get_absolute_url(), user, icon="box", tone="blue")
    return asset


def set_status(asset, user, status, note=""):
    if status == Status.DISPOSED:
        raise NotAllowed(gettext("Use Dispose to take an asset out of the register."))
    if asset.status == Status.DISPOSED:
        raise NotAllowed(gettext("Restore the asset first."))
    if status not in Status.values:
        raise NotAllowed(gettext("Choose a status."))
    old = asset.get_status_display()
    asset.status = status
    if status == Status.IN_USE and not asset.assigned_to_id and not note:
        note = "In use without a named holder."
    asset.save()
    log(asset, Kind.STATUS, user, f"{old} → {asset.get_status_display()}." + (f" {note}" if note else ""))
    return asset


# ------------------------------------------------------------------ maintenance
def add_maintenance(asset, user, record, record_expense=False, status_after=""):
    if asset.status == Status.DISPOSED:
        raise NotAllowed(gettext("A disposed asset has no maintenance."))
    with transaction.atomic():
        record.asset, record.created_by = asset, user
        if record_expense:
            if not record.cost:
                raise NotAllowed(gettext("Enter the cost to record it in expenses."))
            record.expense = _expense(record.date, "maintenance",
                                      f"{record.get_kind_display()} of {asset.tag} · {asset.name}",
                                      record.vendor, record.cost, record.description, user)
        record.save()
        fields = []
        if record.next_due:
            asset.next_service = record.next_due
            fields.append("next_service")
        elif asset.next_service and asset.next_service <= record.date:
            asset.next_service = None  # this was the due service
            fields.append("next_service")
        if status_after and status_after != asset.status and status_after in Status.values \
                and status_after != Status.DISPOSED:
            asset.status = status_after
            fields.append("status")
        if fields:
            asset.save(update_fields=fields + ["updated_at"])
        cost = f" · {_money(record.cost)}" if record.cost else ""
        log(asset, Kind.MAINTENANCE, user, f"{record.get_kind_display()}: {record.description}{cost}"
                                           f"{' by ' + record.vendor if record.vendor else ''}.")
    return record


def maintenance_due(days=SOON_DAYS):
    """Assets in the register whose next service is overdue or within `days`."""
    limit = timezone.localdate() + timedelta(days=days)
    return (Asset.objects.exclude(status=Status.DISPOSED).filter(next_service__isnull=False, next_service__lte=limit)
            .select_related("category", "assigned_to", "department").order_by("next_service"))


def expiring(days=SOON_DAYS):
    """Assets whose warranty or insurance ends within `days` (or has just ended, in the last 30 days)."""
    today = timezone.localdate()
    window = (today - timedelta(days=30), today + timedelta(days=days))
    return (Asset.objects.exclude(status=Status.DISPOSED)
            .filter(Q(warranty_expires__range=window) | Q(insurance_expires__range=window)))


# ------------------------------------------------------------------ leaving the register
def dispose(asset, user, on, method, amount=None, note="", record_income=False):
    from finance.models import Income
    if asset.status == Status.DISPOSED:
        raise NotAllowed(gettext("This asset is already disposed."))
    if method not in Asset.Disposal.values:
        raise NotAllowed(gettext("How was it disposed of?"))
    if record_income and not amount:
        raise NotAllowed(gettext("Enter the amount received to record it as money in."))
    holder = asset.assigned_to
    with transaction.atomic():
        if holder:
            log(asset, Kind.RETURNED, user, "Taken back for disposal.", person=holder)
        asset.status, asset.assigned_to, asset.assigned_on = Status.DISPOSED, None, None
        asset.disposed_on, asset.disposal_method = on, method
        asset.disposal_amount, asset.disposal_note = amount, note
        if record_income:
            asset.disposal_income = Income.objects.create(
                date=on, category=Income.Category.ASSET_SALE, title=f"Sale of {asset.tag} · {asset.name}"[:160],
                received_from=(note.splitlines()[0] if note else "Buyer")[:120], amount=amount,
                method=Income.Method.CASH, notes="Recorded from the asset register.", created_by=user)
        asset.save()
        log(asset, Kind.DISPOSED, user, f"{asset.get_disposal_method_display()} on {on:%d %b %Y}"
                                        f"{' for ' + _money(amount) if amount else ''}." + (f" {note}" if note else ""))
    return asset


def restore(asset, user, note=""):
    """Undo a disposal recorded by mistake. Money already recorded stays in the cash flow."""
    if asset.status != Status.DISPOSED:
        raise NotAllowed(gettext("Only a disposed asset can be restored."))
    asset.status = Status.IN_STORE
    asset.disposed_on, asset.disposal_method, asset.disposal_amount, asset.disposal_note = None, "", None, ""
    asset.save()
    log(asset, Kind.RESTORED, user, note or "Disposal undone.")
    return asset


def held_by(user):
    return (Asset.objects.filter(assigned_to=user).exclude(status=Status.DISPOSED)
            .select_related("category", "department"))


