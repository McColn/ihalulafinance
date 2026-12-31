from django.core.management.base import BaseCommand, CommandError

from finance import collect
from payments import payouts, snippe
from payments.models import Payout


class Command(BaseCommand):
    help = "Ask Snippe about payments still being sent or collected. Run it every few minutes (cron) in case a webhook is missed."

    def handle(self, *args, **options):
        if not snippe.enabled():
            self.stdout.write("Snippe is switched off (SNIPPE_ENABLED in .env).")
            return
        results = [(x.number, x, error) for x, error in payouts.check_open()]
        results += [(x.customer, x, error) for x, error in collect.check_open()]
        queued = Payout.objects.filter(status=Payout.Status.QUEUED).count()
        for name, item, error in results:
            self.stdout.write(f"{name}  {item.key}  {error or item.get_status_display()}")
        self.stdout.write(f"{len(results)} checked.")
        if queued:
            self.stdout.write(f"{queued} still waiting their turn: they are sent at the next run. {snippe.problem()}".rstrip())
        if any(error for _, _, error in results):
            raise CommandError("Some payments could not be checked.")
