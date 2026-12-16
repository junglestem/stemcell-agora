from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connections

from apps.commondata.dbroles import require

ALIAS = "agora_collector"
HEARTBEAT_SECONDS = 60


class Command(BaseCommand):
    help = "Verify the collector login and stay idle with disabled integrations."

    def handle(self, **options):
        require(ALIAS in settings.DATABASES, "Set AGORA_COLLECTOR_DATABASE_URL to start the collector")
        connection = connections[ALIAS]
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_role, session_user")
                require(cursor.fetchone() == (ALIAS, ALIAS), f"{ALIAS} must authenticate as {ALIAS}")
                cursor.execute("SELECT integration_key, enabled FROM public.collector_integration")
                integrations = cursor.fetchall()
        finally:
            connection.close()
        require(not any(enabled for _, enabled in integrations), "Phase A requires every integration to be disabled")

        self.log(f"collector started with {len(integrations)} disabled integrations")
        try:
            while True:
                sleep(HEARTBEAT_SECONDS)
                self.log("collector heartbeat")
        except KeyboardInterrupt:
            pass

    def log(self, message):
        self.stdout.write(message)
        self.stdout.flush()
