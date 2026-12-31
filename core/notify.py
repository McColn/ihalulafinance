"""Send in-system notifications. Any module can use notify()."""
from .models import Notification


def notify(recipients, text, url="", actor=None, icon="bell", tone="indigo"):
    """Notify each recipient once (never the person who caused it)."""
    seen = set()
    rows = []
    for person in recipients:
        if person is None or person.pk in seen or (actor is not None and person.pk == actor.pk):
            continue
        seen.add(person.pk)
        rows.append(Notification(recipient=person, actor=actor, text=text[:255], url=url, icon=icon, tone=tone))
    Notification.objects.bulk_create(rows)
    return len(rows)


def unread_count(user):
    if not getattr(user, "is_authenticated", False):
        return 0
    return Notification.objects.filter(recipient=user, read_at__isnull=True).count()
