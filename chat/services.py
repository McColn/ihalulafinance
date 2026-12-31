"""
The rules of the chat.

Roles decide who may use the chat, create groups, send voice notes or files and delete
messages (the "chat." permissions). People who may use it write to each other. Only members see a
conversation. In a group, its admins rename it, add and remove people and name other
admins; anyone may leave. People delete only their own messages, for everyone.
"""
import json
import os
from datetime import timedelta

from django import forms
from django.contrib.auth.models import Permission
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone
from django.utils.translation import gettext, ngettext

from core.templatetags.ui import tone
from documents.forms import check_upload
from employees.models import Employee

from .models import Conversation, Member, Message, Presence

Kind = Message.Kind
MAX_TEXT = 4000
MAX_VOICE_SECONDS = 300
MAX_VOICE_SIZE = 10 * 1024 * 1024
MAX_MEMBERS = 256
PAGE = 40
ONLINE_FOR = timedelta(seconds=45)
TYPING_FOR = timedelta(seconds=6)
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
VOICE_TYPES = {".webm": "audio/webm", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}


class ChatError(Exception):
    """Something the person can put right; the text is shown to them."""


# ================================================================ people
def can(user, codename):
    return user.has_perm(f"chat.{codename}")


def _require(user, codename):
    if not can(user, codename):
        raise ChatError(gettext("Your role does not allow this in the chat."))


def person_info(p):
    return {"id": p.pk, "name": p.full_name, "initials": p.initials, "tone": tone(p.pk),
            "photo": p.photo.url if p.photo else "", "active": p.is_active,
            "role": " · ".join(x for x in (p.job_title, p.department.name if p.department_id else "") if x)}


def chat_users():
    """Active employees who may use the chat."""
    perm = Permission.objects.filter(content_type__app_label="chat", codename="use_chat").first()
    query = Q(is_superuser=True)
    if perm:
        query |= Q(groups__permissions=perm) | Q(user_permissions=perm)
    return Employee.objects.filter(query, is_active=True).distinct()


def people():
    return chat_users().select_related("department").order_by("first_name", "last_name")


def _pick(ids, exclude=()):
    wanted = {int(i) for i in ids if str(i).isdigit()} - set(exclude)
    return list(chat_users().filter(pk__in=wanted))


def seen(user):
    """Remember that this person has the chat open (written at most every 20 seconds)."""
    now = timezone.now()
    before = Presence.objects.filter(user=user).values_list("seen_at", flat=True).first()
    if before is None:
        Presence.objects.bulk_create([Presence(user=user, seen_at=now)], ignore_conflicts=True)
    elif before < now - timedelta(seconds=20):
        Presence.objects.filter(user=user).update(seen_at=now)


def _lock(conv):
    """Hold a conversation until the transaction ends. A write, and the first thing a transaction
    does: SQLite refuses to turn a read into a write while someone else is writing."""
    Conversation.objects.filter(pk=conv.pk).update(is_group=conv.is_group)


# ================================================================ conversations
def membership(user, pk):
    """This person's place in a conversation, or None when it is not theirs to see."""
    return Member.objects.select_related("conversation").filter(user=user, conversation_id=pk).first()


def direct(user, other_id):
    """The chat between two people, made the first time."""
    other = next(iter(_pick([other_id], exclude=[user.pk])), None)
    if other is None:
        raise ChatError(gettext("Choose someone to write to."))
    key = ":".join(str(i) for i in sorted((user.pk, other.pk)))
    conv = Conversation.objects.filter(direct_key=key).first()
    if conv:
        return conv
    try:
        with transaction.atomic():
            conv = Conversation.objects.create(direct_key=key, created_by=user)
            Member.objects.bulk_create([Member(conversation=conv, user=p) for p in (user, other)])
    except IntegrityError:  # both opened it at the same moment
        conv = Conversation.objects.get(direct_key=key)
    return conv


def _group_name(name):
    name = " ".join((name or "").split())
    if not name:
        raise ChatError(gettext("Give the group a name."))
    if len(name) > 80:
        raise ChatError(gettext("The group name is too long (80 letters at most)."))
    return name


def create_group(user, name, ids):
    _require(user, "create_group")
    name, chosen = _group_name(name), _pick(ids, exclude=[user.pk])
    if not chosen:
        raise ChatError(gettext("Choose at least one person for the group."))
    if len(chosen) >= MAX_MEMBERS:
        raise ChatError(gettext("A group can have {0} people at most.").format(MAX_MEMBERS))
    with transaction.atomic():
        conv = Conversation.objects.create(is_group=True, name=name, created_by=user)
        Member.objects.bulk_create([Member(conversation=conv, user=user, is_admin=True)]
                                   + [Member(conversation=conv, user=p) for p in chosen])
        _system(conv, user, "created", name=name)
    return conv


def _system(conv, user, event, who=(), name=""):
    data = {"event": event, "by": user.full_name, "who": [p.full_name for p in who], "name": name}
    return _add(conv, Message(sender=user, kind=Kind.SYSTEM, text=json.dumps(data)))


def _add(conv, message):
    """Save a message. The conversation is locked first, so ids grow in the order people see them."""
    with transaction.atomic():
        _lock(conv)
        message.conversation = conv
        message.save()
        Conversation.objects.filter(pk=conv.pk).update(last_message=message)
        if message.sender_id:
            Member.objects.filter(conversation=conv, user_id=message.sender_id).update(
                last_read=message.pk, typing_at=None)
    return message


def _require_admin(member):
    if not member.conversation.is_group:
        raise ChatError(gettext("This is not a group."))
    if not member.is_admin:
        raise ChatError(gettext("Only the group's admins can do this."))


@transaction.atomic
def rename(member, name):
    _require_admin(member)
    conv = member.conversation
    conv.name = _group_name(name)
    conv.save(update_fields=["name"])
    _system(conv, member.user, "renamed", name=conv.name)


@transaction.atomic
def add_people(member, ids):
    _require_admin(member)
    _lock(member.conversation)
    conv = Conversation.objects.get(pk=member.conversation_id)
    there = set(conv.members.values_list("user_id", flat=True))
    chosen = _pick(ids, exclude=there)
    if not chosen:
        raise ChatError(gettext("Choose at least one person to add."))
    if len(there) + len(chosen) > MAX_MEMBERS:
        raise ChatError(gettext("A group can have {0} people at most.").format(MAX_MEMBERS))
    start = conv.last_message_id or 0
    Member.objects.bulk_create([Member(conversation=conv, user=p, sees_after=start, last_read=start) for p in chosen])
    _system(conv, member.user, "added", who=chosen)


def _other(member, user_id):
    other = Member.objects.select_related("user").filter(
        conversation=member.conversation, user_id=user_id if str(user_id).isdigit() else 0).first()
    if other is None or other.pk == member.pk:
        raise ChatError(gettext("This person is not in the group."))
    return other


@transaction.atomic
def remove_person(member, user_id):
    _require_admin(member)
    _lock(member.conversation)
    other = _other(member, user_id)
    other.delete()
    _system(member.conversation, member.user, "removed", who=[other.user])


@transaction.atomic
def make_admin(member, user_id):
    _require_admin(member)
    _lock(member.conversation)
    other = _other(member, user_id)
    if not other.is_admin:
        other.is_admin = True
        other.save(update_fields=["is_admin"])
        _system(member.conversation, member.user, "admin", who=[other.user])


@transaction.atomic
def leave(member):
    conv, user = member.conversation, member.user
    if not conv.is_group:
        raise ChatError(gettext("This is not a group."))
    _lock(conv)
    member.delete()
    rest = conv.members.filter(user__is_active=True)
    if rest.exists() and not rest.filter(is_admin=True).exists():  # a group is never left without an admin
        heir = rest.filter(user__in=chat_users()).order_by("pk").first() or rest.order_by("pk").first()
        Member.objects.filter(pk=heir.pk).update(is_admin=True)
    _system(conv, user, "left")


# ================================================================ messages
def _voice_ext(upload):
    """What a recording really is, from its first bytes; None when it is not one."""
    head = upload.read(12)
    upload.seek(0)
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm"
    if head[:4] == b"OggS":
        return ".ogg"
    if head[4:8] == b"ftyp":
        return ".m4a"
    return None


def _clean_peaks(raw):
    values = [v for v in str(raw or "").split(",") if v.isdigit()][:60]
    return ",".join(str(min(int(v), 31)) for v in values)


def _number(raw):
    try:
        return int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return 0


def send(member, text="", voice=None, upload=None, reply_to=None, seconds=0, peaks="", key=""):
    conv, user = member.conversation, member.user
    key = (key or "")[:40] or None
    if key:
        again = Message.objects.filter(sender=user, client_key=key, conversation=conv).first()
        if again:
            return again
    if not conv.is_group and not conv.members.exclude(user=user).filter(user__is_active=True).exists():
        raise ChatError(gettext("This person no longer uses the system, so you cannot write to them."))
    if not conv.is_group and not chat_users().filter(chat_memberships__conversation=conv).exclude(pk=user.pk).exists():
        raise ChatError(gettext("This person cannot use the chat, so you cannot write to them."))
    if voice:
        _require(user, "send_voice")
    elif upload:
        _require(user, "send_file")
    text = (text or "").replace("\x00", "").strip()
    if len(text) > MAX_TEXT:
        raise ChatError(gettext("The message is too long ({0} letters at most).").format(MAX_TEXT))
    message = Message(sender=user, text=text, client_key=key)
    if voice:
        ext = _voice_ext(voice)
        if ext is None:
            raise ChatError(gettext("This recording could not be read. Please record it again."))
        if voice.size > MAX_VOICE_SIZE:
            raise ChatError(gettext("The voice note is too long."))
        message.kind, message.text, message.size = Kind.VOICE, "", voice.size
        message.seconds = max(1, min(_number(seconds), MAX_VOICE_SECONDS))
        message.peaks = _clean_peaks(peaks)
        voice.name = f"voice{ext}"
        message.file = voice
    elif upload:
        try:
            check_upload(upload, False)
        except forms.ValidationError as error:
            raise ChatError(" ".join(error.messages))
        name = os.path.basename(upload.name)
        message.kind = Kind.IMAGE if os.path.splitext(name)[1].lower() in IMAGE_TYPES else Kind.FILE
        message.original_name, message.size, message.file = name[:200], upload.size, upload
    elif not text:
        raise ChatError(gettext("Write a message first."))
    if str(reply_to or "").isdigit():
        message.reply_to = visible(member).filter(pk=reply_to, deleted_at__isnull=True).exclude(
            kind=Kind.SYSTEM).first()
    try:
        return _add(conv, message)
    except IntegrityError:  # the same message arrived twice at once
        again = Message.objects.filter(sender=user, client_key=key).first() if key else None
        if message.file:
            message.file.delete(save=False)
        if again is None:
            raise
        return again


def delete(user, pk):
    _require(user, "delete_message")
    message = Message.objects.filter(pk=pk, sender=user, conversation__members__user=user).exclude(
        kind=Kind.SYSTEM).first()
    if message is None:
        raise ChatError(gettext("You can delete only your own messages."))
    if message.deleted_at is None:
        if message.file:
            message.file.delete(save=False)
        message.text = message.original_name = message.peaks = ""
        message.file, message.deleted_at = "", timezone.now()
        message.save()
    return message


def visible(member):
    return Message.objects.filter(conversation_id=member.conversation_id, pk__gt=member.sees_after)


def mark_read(member, upto):
    upto = min(_number(upto), member.conversation.last_message_id or 0)
    if upto > member.last_read:
        Member.objects.filter(pk=member.pk, last_read__lt=upto).update(last_read=upto)
        member.last_read = upto


def _unread(user):
    """Unread messages of each conversation: {conversation id: number}."""
    rows = (Message.objects.filter(conversation__members__user=user, deleted_at__isnull=True,
                                   pk__gt=F("conversation__members__last_read"))
            .exclude(kind=Kind.SYSTEM).exclude(sender=user)
            .order_by().values("conversation_id").annotate(n=Count("pk")))
    return {r["conversation_id"]: r["n"] for r in rows}


def unread_total(user):
    return sum(_unread(user).values())


# ================================================================ what the page receives
def _ms(when):
    return int(when.timestamp() * 1000)


def system_text(message):
    try:
        d = json.loads(message.text)
    except ValueError:
        return ""
    who = ", ".join(d.get("who", []))
    return {
        "created": gettext("{by} created the group “{name}”"),
        "renamed": gettext("{by} renamed the group to “{name}”"),
        "added": gettext("{by} added {who}"),
        "removed": gettext("{by} removed {who}"),
        "admin": gettext("{by} made {who} a group admin"),
        "left": gettext("{by} left the group"),
    }.get(d.get("event"), "").format(by=d.get("by", ""), who=who, name=d.get("name", ""))


def preview(message):
    """One line about a message, for the chat list and quoted replies."""
    if message.deleted_at:
        return gettext("This message was deleted")
    if message.kind == Kind.SYSTEM:
        return system_text(message)
    if message.kind == Kind.VOICE:
        return gettext("Voice note")
    if message.text:
        return " ".join(message.text[:140].split())
    return gettext("Photo") if message.kind == Kind.IMAGE else message.original_name


def message_info(message, user):
    from django.urls import reverse
    gone = message.deleted_at is not None
    info = {"id": message.pk, "sender": message.sender_id, "me": message.sender_id == user.pk,
            "name": message.sender.full_name if message.sender else gettext("Former employee"),
            "kind": message.kind, "at": _ms(message.created_at), "deleted": gone,
            "text": system_text(message) if message.kind == Kind.SYSTEM else message.text}
    if info["me"]:
        info["key"] = message.client_key
    if message.file and not gone:
        info.update(url=reverse("chat_file", args=[message.pk]), file=message.original_name, size=message.size)
        if message.kind == Kind.VOICE:
            info.update(seconds=message.seconds, peaks=[int(p) for p in message.peaks.split(",") if p])
    if message.reply_to_id and not gone:
        r = message.reply_to
        info["reply"] = {"id": r.pk, "me": r.sender_id == user.pk, "kind": r.kind, "text": preview(r),
                         "name": r.sender.full_name if r.sender else gettext("Former employee")}
    return info


def _with_people(qs):
    return qs.select_related("sender", "reply_to", "reply_to__sender")


def history(member, before=None):
    """A page of messages, oldest first, and whether there are older ones."""
    qs = _with_people(visible(member))
    if before:
        qs = qs.filter(pk__lt=before)
    rows = list(qs.order_by("-pk")[:PAGE + 1])
    return [message_info(m, member.user) for m in reversed(rows[:PAGE])], len(rows) > PAGE


def chats(user, always=None):
    """The chat list, latest first. A direct chat nobody wrote in yet is listed only while it is open."""
    mine = list(Member.objects.filter(user=user).filter(
        Q(conversation__is_group=True) | Q(conversation__last_message__isnull=False) | Q(conversation_id=always))
        .select_related("conversation", "conversation__last_message", "conversation__last_message__sender"))
    unread = _unread(user)
    directs = [m.conversation_id for m in mine if not m.conversation.is_group]
    partner = {m.conversation_id: m.user for m in Member.objects.filter(conversation_id__in=directs)
               .exclude(user=user).select_related("user", "user__department")}
    online = set(Presence.objects.filter(seen_at__gt=timezone.now() - ONLINE_FOR,
                                         user__in=[p.pk for p in partner.values()]).values_list("user_id", flat=True))
    out = []
    for m in mine:
        conv, last = m.conversation, m.conversation.last_message
        if last is not None and last.pk <= m.sees_after:
            last = None
        item = {"id": conv.pk, "group": conv.is_group, "unread": unread.get(conv.pk, 0), "tone": tone(conv.pk),
                "at": _ms(last.created_at if last else m.joined_at if conv.is_group else conv.created_at),
                "last": preview(last) if last else "", "kind": last.kind if last else "",
                "me": bool(last and last.sender_id == user.pk),
                "by": last.sender.first_name if last and last.sender and conv.is_group and last.kind != Kind.SYSTEM else ""}
        if conv.is_group:
            item["name"] = conv.name
        else:
            other = partner.get(conv.pk)
            item["name"] = other.full_name if other else gettext("Former employee")
            item["person"] = person_info(other) if other else None
            item["online"] = bool(other and other.pk in online)
        out.append(item)
    return sorted(out, key=lambda c: -c["at"])


def state(member):
    """The live side of an open conversation: who reads, types and is online."""
    now, user = timezone.now(), member.user
    others = list(Member.objects.filter(conversation=member.conversation).exclude(pk=member.pk).select_related("user"))
    typing = [m.user.first_name for m in others if m.typing_at and m.typing_at > now - TYPING_FOR]
    active = [m for m in others if m.user.is_active] or others
    info = {"typing": typing, "read": min((m.last_read for m in active), default=0)}
    if member.conversation.is_group:
        n = len(others) + 1
        info["status"] = ngettext("{0} member", "{0} members", n).format(n)
    elif others:
        presence = Presence.objects.filter(user=others[0].user).first()
        info["online"] = bool(presence and presence.seen_at > now - ONLINE_FOR)
        info["seen"] = _ms(presence.seen_at) if presence else None
        info["active"] = others[0].user.is_active
        info["can_chat"] = can(others[0].user, "use_chat")
    return info


def details(member):
    conv = member.conversation
    return {"id": conv.pk, "group": conv.is_group, "name": conv.name, "admin": member.is_admin,
            "members": [{**person_info(m.user), "admin": m.is_admin, "me": m.user_id == member.user_id}
                        for m in conv.members.select_related("user", "user__department").order_by(
                            "-is_admin", "user__first_name", "user__last_name")]}


def news(member, after, since):
    """What happened in an open conversation since the page last asked."""
    rows = list(_with_people(visible(member).filter(pk__gt=after)).order_by("pk")[:100])
    gone = visible(member).filter(deleted_at__gte=since).values_list("pk", flat=True) if since else []
    return [message_info(m, member.user) for m in rows], list(gone)
