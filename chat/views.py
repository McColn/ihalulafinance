"""
The chat page and the small JSON endpoints it talks to.

The page asks for news every few seconds ("poll"). Those requests carry X-Background, so
they do not count as activity for the idle sign-out (core/middleware.py).

Someone logged in as another employee ("Log in as") has that person's chats too. Looking around
does not mark messages as read or show the employee as online or typing, so they miss nothing;
what is sent or changed is done in their name, and written to the server log.
"""
from datetime import datetime, timedelta, timezone as dt_timezone
from functools import wraps
import os

from django.contrib.auth.decorators import login_required, permission_required
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext

from accounts.impersonate import impersonator_id, is_impersonating, log

from . import services as chat
from .js_texts import catalog
from .models import Member, Message


def api(method):
    """A JSON endpoint: signed in, as yourself, allowed to chat, with the right method; ChatError becomes a 400."""
    def wrap(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return JsonResponse({"signed_out": True}, status=401)
            if not chat.can(request.user, "use_chat"):
                return JsonResponse({"error": gettext("Your role does not allow this in the chat.")}, status=403)
            if request.method != method:
                return JsonResponse({"error": "method"}, status=405)
            try:
                data = view(request, *args, **kwargs)
            except chat.ChatError as error:
                return JsonResponse({"error": str(error)}, status=400)
            if method == "POST" and is_impersonating(request) and view.__name__ != "poll":
                log.info("chat %s %s message %s as %s (pk %s) by pk %s", view.__name__, kwargs,
                         data.get("message", {}).get("id", "-"), request.user.email, request.user.pk,
                         impersonator_id(request))
            response = JsonResponse(data)
            response["Cache-Control"] = "private, no-store"
            return response
        return inner
    return wrap


def _member(request, pk):
    member = chat.membership(request.user, pk)
    if member is None:
        raise Http404
    member.user = request.user
    return member


def _int(value):
    return int(value) if str(value or "").isdigit() and len(str(value)) < 19 else 0


def _now_ms():
    return int(timezone.now().timestamp() * 1000)


@login_required
@permission_required("chat.use_chat", raise_exception=True)
def index(request, pk=None):
    if not is_impersonating(request):
        chat.seen(request.user)
    return render(request, "chat/index.html", {
        "chat_data": {"me": request.user.pk, "open": pk, "people": [chat.person_info(p) for p in chat.people()],
                      "chats": chat.chats(request.user), "texts": catalog(),
                      "can": {"group": chat.can(request.user, "create_group"), "voice": chat.can(request.user, "send_voice"),
                              "file": chat.can(request.user, "send_file"), "delete": chat.can(request.user, "delete_message")},
                      "maxVoice": chat.MAX_VOICE_SECONDS}})


@api("GET")
def unread(request):
    """For the badge on every page."""
    return {"unread": chat.unread_total(request.user)}


@api("POST")
def poll(request):
    """News for the chat page: the list and, for the open conversation, what changed."""
    user, p = request.user, request.POST
    acting = is_impersonating(request)
    if not acting:
        chat.seen(user)
    out = {"now": _now_ms()}
    pk = _int(p.get("c"))
    if pk:
        member = chat.membership(user, pk)
        if member is None:  # removed from the group meanwhile
            out["gone"] = pk
        else:
            member.user = user
            if not acting:
                if p.get("typing") == "1":
                    Member.objects.filter(pk=member.pk).update(typing_at=timezone.now())
                chat.mark_read(member, p.get("read"))
            since = None
            if _int(p.get("since")):  # a little overlap, so nothing falls between two polls
                try:
                    since = datetime.fromtimestamp(_int(p["since"]) / 1000, dt_timezone.utc) - timedelta(seconds=5)
                except (ValueError, OverflowError, OSError):
                    since = None
            out["messages"], out["deleted"] = chat.news(member, _int(p.get("after")), since)
            out["state"] = chat.state(member)
    out["chats"] = chat.chats(user, always=pk or None)
    return out


@api("GET")
def conversation(request, pk):
    member = _member(request, pk)
    before = _int(request.GET.get("before"))
    now = _now_ms()
    rows, more = chat.history(member, before)
    out = {"messages": rows, "more": more}
    if not before:
        out.update(now=now, last_read=member.last_read, state=chat.state(member), details=chat.details(member))
    return out


@api("GET")
def info(request, pk):
    return {"details": chat.details(_member(request, pk))}


@api("POST")
def send(request, pk):
    member, p, f = _member(request, pk), request.POST, request.FILES
    message = chat.send(member, text=p.get("text"), voice=f.get("voice"), upload=f.get("file"),
                        reply_to=p.get("reply_to"), seconds=p.get("seconds"), peaks=p.get("peaks"), key=p.get("key"))
    return {"message": chat.message_info(message, request.user)}


@api("POST")
def delete(request, pk):
    return {"message": chat.message_info(chat.delete(request.user, pk), request.user)}


@api("POST")
def direct(request):
    return {"id": chat.direct(request.user, request.POST.get("user")).pk}


@api("POST")
def group_new(request):
    return {"id": chat.create_group(request.user, request.POST.get("name"), request.POST.getlist("people")).pk}


@api("POST")
def group_act(request, pk, action):
    member, p = _member(request, pk), request.POST
    if action == "rename":
        chat.rename(member, p.get("name"))
    elif action == "add":
        chat.add_people(member, p.getlist("people"))
    elif action == "remove":
        chat.remove_person(member, p.get("user"))
    elif action == "admin":
        chat.make_admin(member, p.get("user"))
    elif action == "leave":
        chat.leave(member)
        return {"left": True}
    else:
        raise Http404
    return {"details": chat.details(_member(request, pk))}


@login_required
def file(request, pk):
    """A voice note, photo or file: only for the members, never by a public URL."""
    if not chat.can(request.user, "use_chat"):
        raise Http404
    message = Message.objects.filter(pk=pk, deleted_at__isnull=True).exclude(file="").first()
    member = chat.membership(request.user, message.conversation_id) if message else None
    if member is None or message.pk <= member.sees_after:
        raise Http404
    try:
        handle = message.file.open("rb")
    except OSError:
        raise Http404
    ext = os.path.splitext(message.file.name)[1].lower()
    kind = chat.VOICE_TYPES.get(ext) if message.kind == Message.Kind.VOICE else chat.IMAGE_TYPES.get(ext)
    inline = kind is not None and request.GET.get("download") != "1"
    response = FileResponse(handle, as_attachment=not inline, filename=message.original_name or f"voice-note-{pk}{ext}",
                            content_type=kind or "application/octet-stream")
    response["Cache-Control"] = "private, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    return response
