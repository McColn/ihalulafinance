"""
Chat: private conversations between two people, and groups.

* Conversation – a direct chat (two people, one per pair) or a group.
* Member       – who is in it, how far they have read, and whether they are typing.
* Message      – a text, a voice note, a photo or file, or a line such as "Amina added Juma".
* Presence     – when each person last had the chat open.

Messages are private to the members, and to whoever may log in as one of them (see views.py).
They are deliberately not in the admin site.
"""
import os
import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy

from documents.storage import private_storage


def upload_path(instance, filename):
    """chat/2026/12/<random>.webm – never the original name, never a public URL."""
    from django.utils import timezone
    ext = os.path.splitext(filename)[1].lower()
    return f"chat/{timezone.now():%Y/%m}/{uuid.uuid4().hex}{ext}"


class Conversation(models.Model):
    is_group = models.BooleanField(default=False)
    name = models.CharField(max_length=80, blank=True)
    # "3:17" for a direct chat (the lower id first), so two people never get two chats.
    direct_key = models.CharField(max_length=40, unique=True, null=True, blank=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    last_message = models.ForeignKey("Message", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        permissions = [("use_chat", "Can use the chat"), ("create_group", "Can create chat groups"),
                       ("send_voice", "Can send voice notes"), ("send_file", "Can send photos and files in chats"),
                       ("delete_message", "Can delete own chat messages")]

    def __str__(self):
        return self.name or f"Chat {self.pk}"


class Member(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_memberships")
    is_admin = models.BooleanField(default=False)
    joined_at = models.DateTimeField(auto_now_add=True)
    # People added to a group later do not see what was said before they came.
    sees_after = models.PositiveBigIntegerField(default=0)
    last_read = models.PositiveBigIntegerField(default=0)
    typing_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["conversation", "user"], name="one_chat_membership")]


class Message(models.Model):
    class Kind(models.TextChoices):
        TEXT = "text", gettext_lazy("Text")
        VOICE = "voice", gettext_lazy("Voice note")
        IMAGE = "image", gettext_lazy("Photo")
        FILE = "file", gettext_lazy("File")
        SYSTEM = "system", gettext_lazy("Group change")

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.TEXT)
    text = models.TextField(blank=True)  # for a group change: JSON, worded in each reader's language
    file = models.FileField(upload_to=upload_path, storage=private_storage, max_length=255, blank=True)
    original_name = models.CharField(max_length=200, blank=True)
    size = models.PositiveIntegerField(default=0)
    seconds = models.PositiveSmallIntegerField(default=0)
    peaks = models.CharField(max_length=255, blank=True)  # the drawn sound wave: "3,12,27,…"
    reply_to = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # Made by the sender's browser, so a message sent again after a lost connection is kept once.
    client_key = models.CharField(max_length=40, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["sender", "client_key"], name="one_message_per_client_key")]


class Presence(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_presence")
    seen_at = models.DateTimeField()
