"""Texts the chat page writes in the browser; T("English") in chat.js looks them up here."""
from django.utils.translation import gettext, gettext_noop as _

TEXTS = [
    _("Today"), _("Yesterday"), _("You"), _("online"), _("last seen {when}"), _("typing…"), _("{names} typing…"),
    _("Voice note"), _("Photo"), _("This message was deleted"), _("Former employee"), _("Reply"), _("Delete"),
    _("Download"), _("Play"), _("Pause"), _("Playing speed"), _("Not sent. Tap to try again."), _("Sending…"),
    _("{n} unread"), _("No chats found"), _("No chats yet"), _("Start one with the button above."),
    _("No one matches that name."), _("Say hello to {name} 👋"), _("The group is ready. Write the first message."),
    _("Delete this message?"), _("It disappears for everyone in this chat."), _("Leave this group?"),
    _("You will no longer see its messages."), _("Leave group"), _("Remove"), _("Remove {name} from the group?"),
    _("Make admin"), _("Admin"), _("Group info"), _("Contact info"), _("Members"), _("Add people"), _("Rename"),
    _("Group name"), _("Save"), _("Cancel"), _("Next"), _("Create group"), _("New group"), _("New chat"), _("Add"),
    _("{n} chosen"), _("Something went wrong. Please try again."), _("You are offline. Trying again…"),
    _("You are no longer in this group."), _("The microphone is not available. Open the system with https and allow the microphone in your browser."),
    _("Allow the microphone in your browser to record a voice note."), _("No microphone was found on this device."),
    _("This browser cannot record voice notes."), _("Hold on, the recording was too short."),
    _("The file must be smaller than 25 MB."), _("No longer uses the system"),
    _("This person no longer uses the system, so you cannot write to them."),
    _("This person cannot use the chat, so you cannot write to them."), _("Type a name to search…"),
]


def catalog():
    return {t: gettext(t) for t in TEXTS}
