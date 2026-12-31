import shutil
import tempfile
import time
from datetime import timedelta
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from accounts.permissions import catalog_permissions
from core.middleware import SESSION_KEY
from employees.models import Employee

from . import services as chat
from .models import Conversation, Member, Message

PRIVATE = tempfile.mkdtemp(prefix="cms-test-chat-")
WEBM = b"\x1a\x45\xdf\xa3" + b"\0" * 200


def png():
    from PIL import Image
    out = BytesIO()
    Image.new("RGB", (4, 4), "red").save(out, "PNG")
    return out.getvalue()


@override_settings(PRIVATE_MEDIA_ROOT=PRIVATE)
class ChatBase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(PRIVATE, ignore_errors=True)

    def setUp(self):
        mk = lambda first, **kw: Employee.objects.create_user(f"{first.lower()}@corp.test", "x", first_name=first, last_name="T", **kw)
        self.amina, self.juma, self.neema, self.boss = mk("Amina"), mk("Juma"), mk("Neema"), mk("Boss", is_superuser=True)
        self.role = Role.objects.create(name="Chatters")
        self.role.permissions.set([p for key, p in catalog_permissions().items() if key.startswith("chat.")])
        for person in (self.amina, self.juma, self.neema):
            person.groups.add(self.role)

    def only(self, user, *codenames):
        """Leave this person just these chat permissions."""
        role = Role.objects.create(name=f"Only {user.pk}")
        role.permissions.set([catalog_permissions()[f"chat.{c}"] for c in codenames])
        user.groups.set([role])

    def post(self, user, name, /, *args, **data):
        self.client.force_login(user)
        return self.client.post(reverse(name, args=args), data)

    def get(self, user, name, /, *args, **data):
        self.client.force_login(user)
        return self.client.get(reverse(name, args=args), data)

    def direct(self, a=None, b=None):
        return self.post(a or self.amina, "chat_direct", user=(b or self.juma).pk).json()["id"]

    def say(self, user, conv, text="Habari", **data):
        return self.post(user, "chat_send", conv, text=text, **data)

    def group(self, *people, by=None):
        r = self.post(by or self.amina, "chat_group_new", name="Finance team", people=[p.pk for p in people or (self.juma,)])
        return r.json()["id"]

    def poll(self, user, conv=None, /, **data):
        return self.post(user, "chat_poll", **({"c": conv} if conv else {}), **data).json()


class DirectTests(ChatBase):
    def test_two_people_share_one_chat(self):
        conv = self.direct()
        self.assertEqual(self.direct(self.juma, self.amina), conv)
        self.assertEqual(self.poll(self.juma)["chats"], [])  # nothing written yet
        self.poll(self.amina)  # her page is open
        self.assertEqual(self.say(self.amina, conv).json()["message"]["text"], "Habari")
        row = self.poll(self.juma)["chats"][0]
        self.assertEqual((row["name"], row["unread"], row["last"], row["online"]), ("Amina T", 1, "Habari", True))

    def test_reading_clears_the_count_and_shows_the_sender(self):
        conv = self.direct()
        pk = self.say(self.amina, conv).json()["message"]["id"]
        self.assertEqual(self.get(self.juma, "chat_unread").json()["unread"], 1)
        self.assertLess(self.poll(self.amina, conv)["state"]["read"], pk)
        self.poll(self.juma, conv, read=pk + 999)
        self.assertEqual(Member.objects.get(user=self.juma).last_read, pk)
        self.assertEqual(self.get(self.juma, "chat_unread").json()["unread"], 0)
        self.assertEqual(self.poll(self.amina, conv)["state"]["read"], pk)

    def test_poll_brings_only_what_is_new_and_who_types(self):
        conv = self.direct()
        first = self.say(self.amina, conv, "one").json()["message"]["id"]
        self.say(self.amina, conv, "two")
        self.poll(self.amina, conv, typing=1)
        news = self.poll(self.juma, conv, after=first)
        self.assertEqual([m["text"] for m in news["messages"]], ["two"])
        self.assertEqual(news["state"]["typing"], ["Amina"])

    def test_history_comes_in_pages(self):
        conv = Conversation.objects.get(pk=self.direct())
        Message.objects.bulk_create([Message(conversation=conv, sender=self.amina, text=str(i)) for i in range(50)])
        page = self.get(self.amina, "chat_conversation", conv.pk).json()
        self.assertEqual((len(page["messages"]), page["more"], page["messages"][-1]["text"]), (40, True, "49"))
        rest = self.get(self.amina, "chat_conversation", conv.pk, before=page["messages"][0]["id"]).json()
        self.assertEqual((len(rest["messages"]), rest["more"]), (10, False))

    def test_a_message_sent_twice_is_kept_once(self):
        conv = self.direct()
        a, b = (self.say(self.amina, conv, key="k1").json()["message"]["id"] for _ in range(2))
        self.assertEqual(a, b)

    def test_reply_and_delete(self):
        conv = self.direct()
        pk = self.say(self.amina, conv, "Secret figure").json()["message"]["id"]
        reply = self.say(self.juma, conv, "Ok", reply_to=pk).json()["message"]["reply"]
        self.assertEqual((reply["id"], reply["text"]), (pk, "Secret figure"))
        self.assertEqual(self.post(self.juma, "chat_delete", pk).status_code, 400)  # not theirs
        since = int((timezone.now() - timedelta(seconds=1)).timestamp() * 1000)
        self.post(self.amina, "chat_delete", pk)
        self.assertEqual(self.poll(self.juma, conv, after=pk, since=since)["deleted"], [pk])
        r = self.get(self.juma, "chat_conversation", conv)
        self.assertNotContains(r, "Secret figure")
        self.assertEqual(Message.objects.get(pk=pk).text, "")

    def test_people_who_left_the_company(self):
        conv = self.direct()
        Employee.objects.filter(pk=self.juma.pk).update(is_active=False)
        self.assertEqual(self.say(self.amina, conv).status_code, 400)
        self.assertEqual(self.post(self.amina, "chat_direct", user=self.juma.pk).status_code, 400)
        self.assertEqual(self.post(self.amina, "chat_direct", user=self.amina.pk).status_code, 400)

    def test_empty_and_very_long_messages(self):
        conv = self.direct()
        self.assertEqual(self.say(self.amina, conv, "  ").status_code, 400)
        self.assertEqual(self.say(self.amina, conv, "x" * 4001).status_code, 400)


class PrivacyTests(ChatBase):
    def test_only_members_get_in(self):
        conv = self.direct()
        pk = self.post(self.amina, "chat_send", conv, voice=SimpleUploadedFile("v", WEBM), seconds=3).json()["message"]["id"]
        for user in (self.neema, self.boss):  # superusers too
            self.assertEqual(self.get(user, "chat_conversation", conv).status_code, 404)
            self.assertEqual(self.get(user, "chat_info", conv).status_code, 404)
            self.assertEqual(self.say(user, conv).status_code, 404)
            self.assertEqual(self.get(user, "chat_file", pk).status_code, 404)
            self.assertEqual(self.post(user, "chat_delete", pk).status_code, 400)
            news = self.poll(user, conv)
            self.assertNotIn("messages", news)
            self.assertEqual((news["gone"], news["chats"]), (conv, []))

    def test_open_while_logged_in_as_someone_else(self):
        conv = self.direct()
        pk = self.post(self.amina, "chat_send", conv, voice=SimpleUploadedFile("v", WEBM)).json()["message"]["id"]
        self.client.force_login(self.juma)
        session = self.client.session
        session["impersonator_id"] = self.boss.pk
        session.save()
        page = self.client.get(reverse("chat"))
        self.assertContains(page, "data-chat-badge")
        self.assertIn("chat", [g["key"] for g in page.context["nav_menu"]])
        self.assertEqual(self.client.get(reverse("chat_conversation", args=[conv])).status_code, 200)
        self.assertEqual(self.client.get(reverse("chat_file", args=[pk])).status_code, 200)
        self.client.post(reverse("chat_poll"), {"c": conv, "read": pk, "typing": 1})
        self.assertEqual(self.client.get(reverse("chat_unread")).json()["unread"], 1)  # still unread for him
        state = self.poll(self.amina, conv)["state"]
        self.assertEqual((state["online"], state["typing"]), (False, []))
        self.client.force_login(self.juma)
        session = self.client.session
        session["impersonator_id"] = self.boss.pk
        session.save()
        with self.assertLogs("accounts.impersonate", "INFO") as logs:
            r = self.client.post(reverse("chat_send", args=[conv]), {"text": "as him"})
        self.assertEqual(r.json()["message"]["sender"], self.juma.pk)
        self.assertIn(f"by pk {self.boss.pk}", logs.output[0])
        self.assertIn(f"message {r.json()['message']['id']} ", logs.output[0])
        self.assertNotIn("as him", logs.output[0])

    def test_signed_out(self):
        self.assertEqual(self.client.post(reverse("chat_poll")).status_code, 401)
        self.assertEqual(self.client.get(reverse("chat")).status_code, 302)
        self.assertEqual(self.client.get(reverse("chat_file", args=[1])).status_code, 302)

    @override_settings(IDLE_TIMEOUT_MINUTES=10)
    def test_background_checks_do_not_keep_someone_signed_in(self):
        self.client.force_login(self.amina)
        self.client.get(reverse("chat"))
        session = self.client.session
        then = session[SESSION_KEY] = time.time() - 300
        session.save()
        self.client.post(reverse("chat_poll"), HTTP_X_BACKGROUND="1")
        self.assertEqual(self.client.session[SESSION_KEY], then)
        self.client.get(reverse("chat"))
        self.assertGreater(self.client.session[SESSION_KEY], then)
        session = self.client.session
        session[SESSION_KEY] = time.time() - 700
        session.save()
        r = self.client.post(reverse("chat_poll"), HTTP_X_BACKGROUND="1", HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.status_code, 401)

    def test_text_cannot_break_out_of_the_page(self):
        conv = self.direct()
        self.say(self.amina, conv, "</script><script>alert(1)</script>")
        self.assertNotContains(self.get(self.juma, "chat"), "<script>alert(1)")


class PermissionTests(ChatBase):
    def test_offered_in_the_role_editor(self):
        self.assertContains(self.get(self.boss, "role_add"), 'value="chat.create_group"')

    def test_without_the_chat(self):
        conv = self.direct()
        pk = self.post(self.amina, "chat_send", conv, voice=SimpleUploadedFile("v", WEBM)).json()["message"]["id"]
        self.only(self.juma)
        self.assertEqual(self.get(self.juma, "chat").status_code, 403)
        for r in (self.get(self.juma, "chat_unread"), self.poll_raw(self.juma, conv), self.say(self.juma, conv),
                  self.get(self.juma, "chat_conversation", conv)):
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.get(self.juma, "chat_file", pk).status_code, 404)
        page = self.get(self.juma, "dashboard")
        self.assertNotContains(page, reverse("chat_unread"))
        self.assertNotIn("chat", [g["key"] for g in page.context["nav_menu"]])

    def poll_raw(self, user, conv):
        return self.post(user, "chat_poll", c=conv)

    def test_nobody_writes_to_someone_without_the_chat(self):
        conv = self.direct()
        self.only(self.juma)
        self.assertNotIn(self.juma.pk, [p["id"] for p in self.get(self.amina, "chat").context["chat_data"]["people"]])
        self.assertFalse(self.poll(self.amina, conv)["state"]["can_chat"])
        self.assertEqual(self.say(self.amina, conv).status_code, 400)
        self.assertEqual(self.post(self.amina, "chat_direct", user=self.juma.pk).status_code, 400)
        self.assertEqual(self.post(self.amina, "chat_group_new", name="G", people=[self.juma.pk]).status_code, 400)

    def test_each_action_needs_its_permission(self):
        conv = self.direct()
        tries = {
            "create_group": lambda: self.post(self.amina, "chat_group_new", name="G", people=[self.juma.pk]),
            "send_voice": lambda: self.post(self.amina, "chat_send", conv, voice=SimpleUploadedFile("v", WEBM)),
            "send_file": lambda: self.post(self.amina, "chat_send", conv, file=SimpleUploadedFile("a.png", png())),
            "delete_message": lambda: self.post(self.amina, "chat_delete", Message.objects.filter(sender=self.amina, kind="text").last().pk),
        }
        for codename, attempt in tries.items():
            with self.subTest(codename):
                Role.objects.filter(name__startswith="Only").delete()
                self.only(self.amina, "use_chat")
                self.assertEqual(self.say(self.amina, conv).status_code, 200)
                self.assertEqual(attempt().status_code, 400)
                Role.objects.filter(name__startswith="Only").delete()
                self.only(self.amina, "use_chat", codename)
                self.assertEqual(attempt().status_code, 200)


class FileTests(ChatBase):
    def test_voice_note(self):
        conv = self.direct()
        m = self.post(self.amina, "chat_send", conv, voice=SimpleUploadedFile("anything", WEBM), seconds="7.6",
                      peaks="3,99,x,12").json()["message"]
        self.assertEqual((m["kind"], m["seconds"], m["peaks"]), ("voice", 7, [3, 31, 12]))
        self.assertEqual(self.poll(self.juma)["chats"][0]["last"], "Voice note")
        r = self.get(self.juma, "chat_file", m["id"])
        self.assertEqual((r["Content-Type"], b"".join(r.streaming_content)), ("audio/webm", WEBM))
        path = Message.objects.get(pk=m["id"]).file.path
        self.assertTrue(path.startswith(PRIVATE))
        self.post(self.amina, "chat_delete", m["id"])
        self.assertEqual(self.get(self.juma, "chat_file", m["id"]).status_code, 404)
        import os
        self.assertFalse(os.path.exists(path))

    def test_a_voice_note_must_be_a_recording(self):
        r = self.post(self.amina, "chat_send", self.direct(), voice=SimpleUploadedFile("v.webm", b"<html>nope</html>"))
        self.assertEqual(r.status_code, 400)

    def test_photos_and_files(self):
        conv = self.direct()
        m = self.post(self.amina, "chat_send", conv, file=SimpleUploadedFile("site.png", png()), text="Look").json()["message"]
        self.assertEqual((m["kind"], m["text"], m["file"]), ("image", "Look", "site.png"))
        self.assertEqual(self.get(self.juma, "chat_file", m["id"])["Content-Type"], "image/png")
        m = self.post(self.amina, "chat_send", conv, file=SimpleUploadedFile("plan.docx", b"PK")).json()["message"]
        self.assertEqual(m["kind"], "file")
        self.assertIn("attachment", self.get(self.juma, "chat_file", m["id"])["Content-Disposition"])
        r = self.post(self.amina, "chat_send", conv, file=SimpleUploadedFile("x.html", b"<script>"))
        self.assertEqual(r.status_code, 400)


class GroupTests(ChatBase):
    def act(self, user, conv, action, /, **data):
        return self.post(user, "chat_group_act", conv, action, **data)

    def test_everyone_in_the_group_hears(self):
        conv = self.group(self.juma, self.neema)
        self.say(self.juma, conv, "Kikao saa nne")
        for user in (self.amina, self.neema):
            row = self.poll(user)["chats"][0]
            self.assertEqual((row["name"], row["unread"], row["by"], row["last"]), ("Finance team", 1, "Juma", "Kikao saa nne"))
        self.assertEqual(self.poll(self.juma)["chats"][0]["unread"], 0)

    def test_a_group_needs_a_name_and_people(self):
        self.assertEqual(self.post(self.amina, "chat_group_new", name=" ", people=[self.juma.pk]).status_code, 400)
        self.assertEqual(self.post(self.amina, "chat_group_new", name="Me", people=[self.amina.pk]).status_code, 400)

    def test_new_people_do_not_see_the_past(self):
        conv = self.group(self.juma)
        old = self.post(self.amina, "chat_send", conv, voice=SimpleUploadedFile("v", WEBM)).json()["message"]["id"]
        self.say(self.amina, conv, "Before")
        self.act(self.amina, conv, "add", people=[self.neema.pk])
        self.say(self.amina, conv, "After")
        texts = [m["text"] for m in self.get(self.neema, "chat_conversation", conv).json()["messages"]]
        self.assertEqual(texts, ["Amina T added Neema T", "After"])
        self.assertEqual(self.get(self.neema, "chat_file", old).status_code, 404)
        self.assertEqual(self.poll(self.neema)["chats"][0]["unread"], 1)

    def test_only_admins_manage(self):
        conv = self.group(self.juma, self.neema)
        for action, data in (("rename", {"name": "Mine"}), ("add", {"people": [self.boss.pk]}),
                             ("remove", {"user": self.neema.pk}), ("admin", {"user": self.juma.pk})):
            self.assertEqual(self.act(self.juma, conv, action, **data).status_code, 400, action)
        self.assertEqual(self.act(self.amina, conv, "rename", name="Accounts").json()["details"]["name"], "Accounts")
        self.act(self.amina, conv, "admin", user=self.juma.pk)
        self.act(self.juma, conv, "remove", user=self.neema.pk)
        self.assertEqual(self.poll(self.neema, conv)["gone"], conv)
        self.assertEqual(self.say(self.neema, conv).status_code, 404)

    def test_leaving_never_leaves_a_group_without_an_admin(self):
        conv = self.group(self.juma, self.neema)
        self.assertTrue(self.act(self.amina, conv, "leave").json()["left"])
        self.assertTrue(Member.objects.get(conversation=conv, user=self.juma).is_admin)
        self.assertIn("left the group", self.poll(self.juma)["chats"][0]["last"])

    def test_a_direct_chat_is_not_a_group(self):
        conv = self.direct()
        self.assertEqual(self.act(self.amina, conv, "add", people=[self.neema.pk]).status_code, 400)
        self.assertEqual(self.act(self.amina, conv, "leave").status_code, 400)

    def test_group_changes_are_worded_in_the_readers_language(self):
        conv = self.group(self.juma)
        Employee.objects.filter(pk=self.juma.pk).update(language="sw")
        self.assertIn("ameunda kikundi", self.poll(self.juma)["chats"][0]["last"])


class PageTests(ChatBase):
    def test_page_menu_and_badge(self):
        conv = self.direct()
        self.say(self.amina, conv)
        r = self.get(self.juma, "chat")
        self.assertContains(r, "data-chat-badge")
        self.assertEqual(next(g for g in r.context["nav_menu"] if g["key"] == "chat")["badge"], 1)
        self.assertEqual(self.get(self.juma, "chat_open", conv).context["chat_data"]["open"], conv)

    def test_the_list_costs_the_same_however_many_chats(self):
        def cost():
            from django.db import connection
            from django.test.utils import CaptureQueriesContext
            with CaptureQueriesContext(connection) as q:
                chat.chats(self.amina)
            return len(q)
        self.say(self.amina, self.direct())
        one = cost()
        for other in (self.neema, self.boss):
            self.say(self.amina, self.direct(self.amina, other))
        self.say(self.amina, self.group(self.juma))
        self.assertEqual(cost(), one)
