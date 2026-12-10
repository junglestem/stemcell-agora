from django.core.management.base import BaseCommand

from apps.logs import services


class Command(BaseCommand):
    help = "Trim log entries older than 12 months (the retention rule). Idempotent; safe to run as often as you like."

    def handle(self, *args, **opts):
        self.stdout.write(f"logs: trimmed={services.trim()}")
