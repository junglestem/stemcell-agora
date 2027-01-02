from datetime import datetime, timezone

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from apps.commondata.collector.retention import sweep


class Command(BaseCommand):
    help = "Report expired collector history and logs. Pass --apply to trim them."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        alias = "agora_collector" if "agora_collector" in settings.DATABASES else settings.AGORA_DB_ALIAS
        counts = sweep(connections[alias], datetime.now(timezone.utc), apply=options["apply"])
        if counts is None:
            raise CommandError("Another retention sweep is running.")
        action = "trimmed" if options["apply"] else "would trim"
        self.stdout.write(f"{action}: {counts}")
