"""Add the standard leadership ranks (Staff, Supervisor, Head of department / Manager, Director).

Safe to run any time: ranks that already exist (by name) are left untouched.
"""
from django.core.management.base import BaseCommand

from employees.models import LeadershipRank
from employees.rank_defaults import seed


class Command(BaseCommand):
    help = "Add any missing standard leadership rank. Existing ranks are kept as they are."

    def handle(self, *args, **options):
        added = seed(LeadershipRank)
        for r in LeadershipRank.objects.order_by("level"):
            flags = [f for f, on in (("final approval", r.can_approve), ("department heads", r.for_department_heads)) if on]
            self.stdout.write(f"  {r.level:>4}  {r.name}  ({r.get_scope_display()}{', ' + ', '.join(flags) if flags else ''})")
        self.stdout.write(self.style.SUCCESS(f"Added {added} rank(s)." if added else "All standard ranks already exist."))
