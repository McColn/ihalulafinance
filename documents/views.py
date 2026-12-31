from collections import Counter

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from core.dates import local_date
from core.decorators import perm_required
from payments import services as pay_flow

from . import services as flow
from . import watermark
from .forms import AccessRequestForm, ApproveAccessForm, FolderForm, MoveForm, ReasonForm, ShareForm, UploadForm
from .models import AccessRequest, Category, Document, DocumentEvent, DocumentGrant, Folder

MANAGE = flow.MANAGE


def _is_fetch(request):
    return request.headers.get("X-Requested-With") == "fetch"


def _next(request, default):
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and url_has_allowed_host_and_scheme(nxt, {request.get_host()}, require_https=request.is_secure()):
        return nxt
    return default


# ================================================================ the top tabs
TABS = [
    ("all", gettext_lazy("All folders"), "library", "library"),
    ("mine", gettext_lazy("My files"), "user", "my_files"),
    ("access", gettext_lazy("With access"), "eye", "library_access"),
    ("locked", gettext_lazy("No access"), "lock", "library_locked"),
    ("requests", gettext_lazy("Access requests"), "key", "access_list"),
    ("granted", gettext_lazy("Granted access"), "user-plus", "granted_list"),
]


def _tabs(user, active, access=None):
    access = flow.folder_access(user) if access is None else access
    counts = {
        "all": len(access),
        "mine": Document.objects.filter(uploaded_by=user).count(),
        "access": sum(1 for v in access.values() if v != "none"),
        "locked": sum(1 for v in access.values() if v == "none"),
        "requests": flow.access_inbox(user).count() or AccessRequest.objects.filter(
            requester=user, status=AccessRequest.Status.PENDING).count(),
        "granted": flow._active_grants(user).count(),
    }
    return [{"key": k, "label": label, "icon": icon, "url": reverse(url), "count": counts[k],
             "alert": k == "requests" and flow.access_inbox(user).exists()}
            for k, label, icon, url in TABS]


def _base_ctx(request, active, access=None):
    user = request.user
    return {
        "tabs": _tabs(user, active, access), "tab": active,
        "can_manage": flow.can_manage(user), "can_approve": flow.can_approve(user),
        "sees_all": flow.sees_everything(user),
    }


# ================================================================ the library
ACCESS_LABELS = {
    "all": (gettext_lazy("Full access"), "green", "eye"),
    "full": (gettext_lazy("Access granted"), "green", "check"),
    "some": (gettext_lazy("Some files"), "amber", "eye"),
    "none": (gettext_lazy("Upload only"), "slate", "upload"),
}


def _decorate(folders, access, counts, by_parent):
    out = []
    for f in folders:
        label, tone, icon = ACCESS_LABELS[access.get(f.pk, "none")]
        out.append({"folder": f, "access": access.get(f.pk, "none"), "access_label": label, "access_tone": tone,
                    "access_icon": icon, "count": counts.get(f.pk, 0), "children": len(by_parent.get(f.pk, []))})
    return out


def _counts(folders):
    direct = Counter(Document.objects.values_list("folder_id", flat=True))
    by_parent = {}
    for f in folders:
        by_parent.setdefault(f.parent_id, []).append(f.pk)
    totals = {}

    def total(pk, seen=frozenset()):
        if pk in totals:
            return totals[pk]
        n = direct.get(pk, 0) + sum(total(c, seen | {pk}) for c in by_parent.get(pk, []) if c not in seen)
        totals[pk] = n
        return n
    for f in folders:
        total(f.pk)
    return totals, by_parent


def _mark_rows(user, rows):
    ids = [d.pk for d in rows]
    open_ids = set(flow.openable(user).filter(pk__in=ids).values_list("pk", flat=True)) if ids else set()
    down_ids = set(flow.downloadable(user).filter(pk__in=ids).values_list("pk", flat=True)) if ids else set()
    pending = set(AccessRequest.objects.filter(requester=user, status=AccessRequest.Status.PENDING,
                                               document_id__in=ids).values_list("document_id", flat=True))
    for d in rows:
        d.can_open = d.pk in open_ids
        d.can_download = d.pk in down_ids
        d.is_pending = d.pk in pending
    return rows


@login_required
def library(request, tab="all"):
    user = request.user
    folders = list(Folder.objects.all())
    access = flow.folder_access(user, folders)
    counts, by_parent = _counts(folders)
    q = request.GET.get("q", "").strip()
    category = request.GET.get("category", "")

    if tab == "all":
        shown = [f for f in folders if f.parent_id is None]
    elif tab == "mine":  # their own files, whichever folder they are in
        shown = []
    elif tab == "access":
        shown = [f for f in folders if access.get(f.pk) != "none"]
    else:
        shown = [f for f in folders if access.get(f.pk) == "none"]
    if q and tab != "mine":
        shown = [f for f in folders if q.lower() in f.name.lower()
                 and (tab == "all" or (access.get(f.pk) != "none") == (tab == "access"))]
    cards = _decorate(sorted(shown, key=lambda f: f.name.lower()), access, counts, by_parent)

    rows = []
    if q or category or tab == "mine":
        docs = Document.objects.select_related("folder", "uploaded_by", "payment_request")
        if q:
            docs = docs.filter(Q(title__icontains=q) | Q(reference__icontains=q) | Q(description__icontains=q)
                               | Q(original_name__icontains=q))
        if category in Category.values:
            docs = docs.filter(category=category)
        docs = docs.filter(uploaded_by=user).order_by("-created_at") if tab == "mine" else docs.order_by("title")
        rows = _mark_rows(user, list(docs[:300]))
        if tab == "access":
            rows = [d for d in rows if d.can_open or d.can_download]
        elif tab == "locked":
            rows = [d for d in rows if not d.can_open and not d.can_download]

    ctx = _base_ctx(request, tab, access)
    ctx.update({
        "cards": cards, "rows": rows, "show_files": bool(q or category or tab == "mine"),
        "upload_form": UploadForm(folders=folders) if folders else None,
        "q": q, "category": category, "categories": Category.choices, "searching": bool(q or category),
        "stats": [
            {"label": gettext("Folders"), "value": len(folders), "icon": "library", "tone": "indigo",
             "note": gettext("{0} main folders").format(sum(1 for f in folders if f.parent_id is None))},
            {"label": gettext("Files you can open"), "value": flow.openable(user).count(), "icon": "eye",
             "tone": "green", "note": gettext("of {0} files").format(Document.objects.count())},
            {"label": gettext("Your files"), "value": Document.objects.filter(uploaded_by=user).count(),
             "icon": "upload", "tone": "blue", "note": gettext("in every folder")},
        ],
    })
    return render(request, "documents/library.html", ctx)


@login_required
def folder_detail(request, pk, share_form=None):
    user = request.user
    folders = list(Folder.objects.all())
    current = next((f for f in folders if f.pk == pk), None)
    if current is None:
        raise Http404(gettext("No such folder."))
    access = flow.folder_access(user, folders)
    counts, by_parent = _counts(folders)
    children = sorted((f for f in folders if f.parent_id == current.pk), key=lambda f: f.name.lower())
    rows = _mark_rows(user, list(current.documents.select_related("uploaded_by", "payment_request").order_by("title")))
    missing = flow.missing_access(user, current)
    ctx = _base_ctx(request, "all" if access.get(pk) != "none" else "locked", access)
    ctx.update({
        "current": current, "crumbs": current.ancestors(), "subfolders": _decorate(children, access, counts, by_parent),
        "rows": rows, "access": access.get(pk, "none"), "access_label": ACCESS_LABELS[access.get(pk, "none")],
        "missing": missing,
        "upload_form": UploadForm(folder=current, folders=folders),
        "can_edit": flow.can_edit_folder(user, current), "can_delete": flow.can_delete_folder(user, current),
        "move_form": MoveForm() if flow.can_manage(user) else None,
    })
    ctx.update(_share_ctx(request, current, share_form))
    return render(request, "documents/folder.html", ctx)


# ---------------------------------------------------------------- uploads
@login_required
def upload(request):
    """Everyone uploads into any folder."""
    user = request.user
    if request.method != "POST":
        return redirect(reverse("library") + "?upload=1")
    form = UploadForm(request.POST, request.FILES)
    if form.is_valid():
        doc = flow.upload(form.save(commit=False), user, form.cleaned_data["folder"])
        messages.success(request, gettext("“{0}” was uploaded to {1} as {2}.").format(doc.title, doc.folder.name, doc.reference))
        return redirect(doc.folder)
    folder = form.cleaned_data.get("folder")
    messages.error(request, " ".join(str(e) for errs in form.errors.values() for e in errs))
    return redirect((folder.get_absolute_url() if folder else reverse("library")) + "?upload=1")


# ---------------------------------------------------------------- folders (managers)
def _folder_form(request, folder=None):
    initial = {}
    if folder is None and request.GET.get("parent", "").isdigit():
        initial["parent"] = int(request.GET["parent"])
    form = FolderForm(request.POST or None, instance=folder, initial=initial)
    back = _next(request, "")
    if request.method == "POST" and form.is_valid():
        saved = form.save(commit=False)
        if not saved.pk:
            saved.created_by = request.user
        saved.save()
        messages.success(request, gettext("Folder “{0}” has been saved.").format(saved.name))
        return redirect(back or saved.get_absolute_url())
    ctx = {"form": form, "editing": folder, "next": back}
    if _is_fetch(request):
        return render(request, "documents/_folder_form.html", ctx)
    return render(request, "documents/folder_form_page.html", ctx)


@perm_required(MANAGE)
def folder_add(request):
    return _folder_form(request)


@perm_required(MANAGE)
def folder_edit(request, pk):
    return _folder_form(request, get_object_or_404(Folder, pk=pk))


@require_POST
@perm_required(MANAGE)
def folder_delete(request, pk):
    folder = get_object_or_404(Folder, pk=pk)
    if folder.children.exists() or folder.documents.exists():
        messages.error(request, gettext("“{0}” is not empty. Move or delete what is inside first.").format(folder.name))
        return redirect(folder)
    parent = folder.parent
    name = folder.name
    folder.delete()
    messages.success(request, gettext("Folder “{0}” has been deleted.").format(name))
    return redirect(parent.get_absolute_url() if parent else "library")


@require_POST
@perm_required(MANAGE)
def folder_seed(request):
    from .defaults import seed_folders
    added = seed_folders(request.user)
    if added:
        messages.success(request, gettext("Added {0} standard folders.").format(added))
    else:
        messages.info(request, gettext("All the standard folders are already there."))
    return redirect("library")


# ================================================================ opening files
def _viewer_line(user):
    return f"{user.full_name} · {format(local_date(timezone.localtime()), '%d %b %Y %H:%M')}"


def _send_file(obj, inline):
    try:
        handle = obj.file.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404(gettext("The file is missing."))
    response = FileResponse(handle, as_attachment=not inline, filename=obj.original_name)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _page_response(obj, n, user):
    """One page of a document as an image, watermarked when confidential."""
    try:
        path = obj.file.path
        if obj.kind == "pdf":
            data = watermark.render_pdf_page(path, n - 1, _viewer_line(user), obj.is_confidential)
        elif obj.kind == "image" and n == 1:
            data = watermark.render_image(path, _viewer_line(user), obj.is_confidential)
        else:
            raise Http404
    except (IndexError, FileNotFoundError):
        raise Http404
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response


def _get_document(pk):
    return get_object_or_404(Document.objects.select_related("folder", "department", "uploaded_by",
                                                             "payment_request"), pk=pk)


def _require_open(request, doc):
    if not flow.can_open(request.user, doc):
        raise Http404(gettext("No such document."))


@login_required
def document_detail(request, pk, access_form=None, share_form=None):
    doc = _get_document(pk)
    user = request.user
    can_open = flow.can_open(user, doc)
    missing = flow.missing_access(user, doc)
    pending = flow.pending_request(user, doc) if missing else None
    approver = flow.can_approve(user)
    ctx = _base_ctx(request, "all" if can_open else "locked")
    ctx.update({
        "doc": doc, "can_open": can_open, "can_download": flow.can_download(user, doc),
        "missing": missing, "pending": pending,
        "access_form": access_form or (AccessRequestForm(missing=missing, confidential=doc.is_confidential)
                                       if missing and not pending else None),
        "open_access": access_form is not None or request.GET.get("request") == "1",
        "crumbs": doc.folder.ancestors() + [doc.folder],
        "events": list(doc.events.select_related("user")[:40]) if (approver or can_open) else [],
        "payment_visible": doc.payment_request_id is not None and pay_flow.can_see(user, doc.payment_request),
        "can_move": flow.can_move(user, doc), "can_delete": flow.can_delete(user, doc),
        "move_form": MoveForm(initial={"folder": doc.folder_id}) if flow.can_move(user, doc) else None,
        "is_owner": doc.uploaded_by_id == user.pk,
    })
    ctx.update(_share_ctx(request, doc, share_form))
    return render(request, "documents/document_detail.html", ctx)


def _share_ctx(request, target, share_form=None):
    """For those who give access: who has it on this file or folder, and the form to share it.
    Access on any folder above covers the target too."""
    user = request.user
    if not flow.can_share(user):
        return {"grants": [], "share_form": None}
    is_folder = isinstance(target, Folder)
    folder = target if is_folder else target.folder
    covering = Q(folder_id__in=[f.pk for f in folder.ancestors() + [folder]])
    if not is_folder:
        covering |= Q(document=target)
    return {
        "grants": list(DocumentGrant.objects.filter(covering).select_related(
            "user", "user__department", "department", "granted_by", "folder", "document")),
        "share_form": share_form or ShareForm(user=user, confidential=not is_folder and target.is_confidential),
        "open_share": share_form is not None or request.GET.get("share") == "1",
    }


@login_required
def document_view(request, pk):
    doc = _get_document(pk)
    _require_open(request, doc)
    flow.log(doc, request.user, DocumentEvent.Action.VIEWED)
    can_download = flow.can_download(request.user, doc)
    pages = 1
    if doc.kind == "pdf":
        try:
            pages = watermark.pdf_page_count(doc.file.path)
        except Exception:
            pages = 0
    return render(request, "documents/viewer.html", {
        "obj": doc, "number": doc.number, "back_url": doc.get_absolute_url(), "pages": range(1, pages + 1),
        "page_count": pages, "page_url": reverse("document_page", args=[doc.pk, 0])[:-2],
        "file_url": reverse("document_file", args=[doc.pk]),
        # Without download rights a file is only ever shown as page images (watermarked when confidential),
        # so the browser's own viewer cannot save it.
        "as_images": doc.previewable and (doc.is_confidential or not can_download),
        "can_download": can_download, "folder": doc.folder,
    })


@login_required
def document_page(request, pk, n):
    doc = _get_document(pk)
    _require_open(request, doc)
    return _page_response(doc, n, request.user)


@login_required
def document_file(request, pk):
    doc = _get_document(pk)
    inline = request.GET.get("inline") == "1"
    if not flow.can_download(request.user, doc):
        raise Http404
    if not inline:
        flow.log(doc, request.user, DocumentEvent.Action.DOWNLOADED)
    return _send_file(doc, inline=inline)


@require_POST
@login_required
def document_move(request, pk):
    doc = _get_document(pk)
    form = MoveForm(request.POST)
    if form.is_valid():
        try:
            flow.move(doc, request.user, form.cleaned_data["folder"])
            messages.success(request, gettext("“{0}” was moved to {1}.").format(doc.title, doc.folder.path_label))
        except flow.NotAllowed as error:
            messages.error(request, str(error))
    else:
        messages.error(request, gettext("Choose the folder to move it to."))
    return redirect(_next(request, doc.get_absolute_url()))


@require_POST
@login_required
def document_delete(request, pk):
    doc = _get_document(pk)
    title = doc.title
    try:
        folder = flow.delete(doc, request.user)
    except flow.NotAllowed as error:
        messages.error(request, str(error))
        return redirect(doc)
    messages.success(request, gettext("“{0}” was deleted.").format(title))
    return redirect(folder)


# ================================================================ access requests
@require_POST
@login_required
def access_new(request, pk):
    doc = _get_document(pk)
    missing = flow.missing_access(request.user, doc)
    form = AccessRequestForm(request.POST, missing=missing, confidential=doc.is_confidential)
    if form.is_valid():
        try:
            ar = flow.request_access(doc, request.user, form.cleaned_data["wants"], form.cleaned_data["reason"])
            flow.email_approvers(ar, request.build_absolute_uri(ar.get_absolute_url()))
        except flow.NotAllowed as error:
            messages.error(request, str(error))
            return redirect(doc)
        messages.success(request, gettext("Your request ({0}) was sent. You will be notified of the answer.").format(ar.number))
        return redirect(doc)
    return document_detail(request, pk, access_form=form)


REQUEST_TABS = {"waiting": (gettext_lazy("Waiting for my decision"), "inbox"),
                "mine": (gettext_lazy("My requests"), "send"), "all": (gettext_lazy("All requests"), "layers")}


@login_required
def access_list(request):
    user = request.user
    approver = flow.can_approve(user)
    inbox = flow.access_inbox(user)
    sub = request.GET.get("show") or ("waiting" if approver else "mine")
    if sub not in REQUEST_TABS or (sub in ("waiting", "all") and not approver):
        sub = "mine"
    base = AccessRequest.objects.select_related("document", "document__folder", "folder", "requester",
                                                "requester__department", "decided_by")
    if sub == "waiting":
        rows = base.filter(pk__in=inbox.values("pk")).order_by("created_at")
    elif sub == "mine":
        rows = base.filter(requester=user)
    else:
        rows = base.all()
    status = request.GET.get("status", "")
    if sub != "waiting" and status in AccessRequest.Status.values:
        rows = rows.filter(status=status)
    subtabs = [{"key": k, "label": label, "icon": icon,
                "count": inbox.count() if k == "waiting" else (
                    AccessRequest.objects.filter(requester=user, status="pending").count() if k == "mine" else None)}
               for k, (label, icon) in REQUEST_TABS.items() if k == "mine" or approver]
    ctx = _base_ctx(request, "requests")
    ctx.update({"rows": list(rows[:300]), "sub": sub, "subtabs": subtabs, "status": status,
                "statuses": AccessRequest.Status.choices})
    return render(request, "documents/access_list.html", ctx)


def _current_access(person, target):
    if isinstance(target, Document):
        return {"open": flow.can_open(person, target), "download": flow.can_download(person, target)}
    missing = flow.missing_access(person, target)
    return {"open": missing not in ("open", "both"), "download": missing not in ("download", "both")}


def _get_access(request, pk):
    ar = get_object_or_404(AccessRequest.objects.select_related(
        "document", "document__folder", "folder", "requester", "requester__department", "decided_by"), pk=pk)
    if not flow.can_see_access(request.user, ar):
        raise Http404
    return ar


@login_required
def access_detail(request, pk, forms=None):
    ar = _get_access(request, pk)
    user = request.user
    forms = forms or {}
    confidential = bool(ar.document_id and ar.document.is_confidential)
    target = ar.target
    ctx = _base_ctx(request, "requests")
    ctx.update({
        "ar": ar, "can_decide": flow.can_decide(user, ar), "can_cancel": flow.can_cancel_access(user, ar),
        "open_panel": forms.get("open", ""),
        "current": _current_access(ar.requester, target),
    })
    if ctx["can_decide"]:
        ctx["approve_form"] = forms.get("approve") or ApproveAccessForm(wants=ar.wants, confidential=confidential)
        ctx["decline_form"] = forms.get("decline") or ReasonForm()
    return render(request, "documents/access_detail.html", ctx)


@require_POST
@login_required
def access_act(request, pk, action):
    ar = _get_access(request, pk)
    user = request.user
    if action == "cancel":
        try:
            flow.cancel_access(ar, user)
            messages.success(request, gettext("{0} was cancelled.").format(ar.number))
        except flow.NotAllowed as error:
            messages.error(request, str(error))
        return redirect(ar)
    confidential = bool(ar.document_id and ar.document.is_confidential)
    form = {"approve": lambda: ApproveAccessForm(request.POST, confidential=confidential),
            "decline": lambda: ReasonForm(request.POST)}.get(action)
    if form is None:
        raise Http404
    form = form()
    if form.is_valid():
        d = form.cleaned_data
        try:
            if action == "approve":
                flow.approve_access(ar, user, d["grant"], d["expires_on"], d["note"])
                messages.success(request, gettext("Access granted to {0}.").format(ar.requester.full_name))
            else:
                flow.decline_access(ar, user, d["reason"])
                messages.success(request, gettext("{0} was declined. {1} has been told why.").format(ar.number, ar.requester.full_name))
        except flow.NotAllowed as error:
            messages.error(request, str(error))
        return redirect(_next(request, ar.get_absolute_url()))
    return access_detail(request, pk, forms={action: form, "open": action})


# ================================================================ sharing directly
def _share(request, target, page):
    if request.method != "POST":  # e.g. the page reloaded after an error
        return redirect(target.get_absolute_url() + "?share=1")
    if not flow.can_share(request.user):
        raise PermissionDenied
    confidential = isinstance(target, Document) and target.is_confidential
    form = ShareForm(request.POST, user=request.user, confidential=confidential)
    if form.is_valid():
        d = form.cleaned_data
        try:
            flow.share(target, request.user, d["people"], d["departments"], d["grant"], d["expires_on"])
        except flow.NotAllowed as error:
            form.add_error(None, str(error))
        else:
            names = [x.name for x in d["departments"]] + [p.full_name for p in d["people"]]
            more = gettext(" and {0} more").format(len(names) - 3) if len(names) > 3 else ""
            messages.success(request, gettext("Shared with {0}. They have been notified.").format(", ".join(names[:3]) + more))
            return redirect(target)
    return page(request, target.pk, share_form=form)


@login_required
def document_share(request, pk):
    return _share(request, _get_document(pk), document_detail)


@login_required
def folder_share(request, pk):
    return _share(request, get_object_or_404(Folder, pk=pk), folder_detail)


# ================================================================ granted access
@login_required
def granted_list(request):
    user = request.user
    approver = flow.can_approve(user)
    show = request.GET.get("show", "mine")
    if show != "all" or not approver:
        show = "mine"
    base = DocumentGrant.objects.select_related("document", "document__folder", "folder", "user",
                                                "user__department", "department", "granted_by")
    rows = base.filter(pk__in=flow.grants_for(user).values("pk")) if show == "mine" else base.all()
    today = timezone.localdate()
    ctx = _base_ctx(request, "granted")
    ctx.update({
        "rows": list(rows[:300]), "show": show, "today": today,
        "subtabs": [{"key": "mine", "label": gettext("Granted to me"), "icon": "user",
                     "count": flow._active_grants(user).count()}]
                   + ([{"key": "all", "label": gettext("Everyone's access"), "icon": "users",
                        "count": DocumentGrant.objects.filter(Q(expires_on__isnull=True) | Q(expires_on__gte=today)).count()}]
                      if approver else []),
    })
    return render(request, "documents/granted_list.html", ctx)


@require_POST
@login_required
def grant_revoke(request, pk):
    grant = get_object_or_404(DocumentGrant.objects.select_related("user", "department", "document", "folder"), pk=pk)
    name, who = grant.target_name, grant.who
    try:
        flow.revoke_grant(grant, request.user)
    except flow.NotAllowed as error:
        messages.error(request, str(error))
    else:
        messages.success(request, gettext("{0} can no longer use “{1}”.").format(who, name))
    return redirect(_next(request, reverse("granted_list")))
