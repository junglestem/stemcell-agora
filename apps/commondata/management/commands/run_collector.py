import os
from datetime import datetime, timezone
from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connections

from apps.commondata.collector.pollers import REGISTRY
from apps.commondata.collector.schedule import cycle
from apps.commondata.dbroles import require

ALIAS = "agora_collector"
HEARTBEAT_SECONDS = 60


class Command(BaseCommand):
    help = "Poll enabled collector integrations on their cadence and stay idle while every integration is disabled."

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
        enabled = sum(1 for _, on in integrations if on)
        if enabled:
            self.log(f"collector started with {enabled} enabled integrations")
        else:
            self.log(f"collector started with {len(integrations)} disabled integrations")
        try:
            while True:
                try:
                    cycle(
                        connections[ALIAS], now=datetime.now(timezone.utc), environ=os.environ, registry=REGISTRY, log=self.log,
                    )
                except Exception as exc:
                    self.log(f"collector cycle failed: {type(exc).__name__}")
                finally:
                    connections[ALIAS].close()
                sleep(HEARTBEAT_SECONDS)
                self.log("collector heartbeat")
        except KeyboardInterrupt:
            pass

    def log(self, message):
        self.stdout.write(message)
        self.stdout.flush()
