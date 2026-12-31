"""Try the SMS settings in .env: python manage.py send_test_sms 0712345678"""
from django.core.management.base import BaseCommand, CommandError

from core.models import CompanySettings
from core.sms import SmsError, backend, delivers_for_real, send_sms
from employees.phone import normalize_phone


class Command(BaseCommand):
    help = "Send one test SMS with the settings in .env (with a real gateway it costs one SMS)."

    def add_arguments(self, parser):
        parser.add_argument("phone")

    def handle(self, *args, phone, **options):
        to = normalize_phone(phone)
        if not to:
            raise CommandError(f"'{phone}' is not a phone number.")
        try:
            send_sms(to, f"Test message from {CompanySettings.load().name}. SMS works.")
        except SmsError as error:
            raise CommandError(str(error))
        if delivers_for_real():
            self.stdout.write(self.style.SUCCESS(f"{backend()} accepted the message for {to}. It should arrive in a moment."))
        else:
            self.stdout.write("Nothing was sent: SMS only goes to the terminal. Set SMS_PROVIDER=beem in .env to send.")
