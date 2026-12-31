from django.core.management.base import BaseCommand

from documents.defaults import seed_folders, seed_librarian_role


class Command(BaseCommand):
    help = "Add the standard library folders and a Librarian role, if missing. Nothing existing is changed."

    def handle(self, *args, **options):
        added = seed_folders()
        role = seed_librarian_role()
        self.stdout.write(self.style.SUCCESS(
            f"{added} folder(s) added; Librarian role {'created' if role else 'already there'}."))
