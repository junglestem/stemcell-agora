import os

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connections, transaction
from django.utils import timezone

from apps.commondata.collector.heartbeat import read_max_threads
from apps.commondata.collector.qbo_retention import retire_exchange_rates
from apps.commondata.dbroles import require

ALIAS = "agora_collector"


class Command(BaseCommand):
    help = "Run the collector Huey worker. Due polls follow the deployment beat."

    def handle(self, **options):
        require(ALIAS in settings.DATABASES, "Set AGORA_COLLECTOR_DATABASE_URL to start the collector")
        connection = connections[ALIAS]
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_role, session_user")
                require(cursor.fetchone() == (ALIAS, ALIAS), f"{ALIAS} must authenticate as {ALIAS}")
                cursor.execute("SELECT integration_key, enabled FROM public.collector_integration")
                integrations = cursor.fetchall()
                max_threads = read_max_threads(cursor)
            require(os.environ.get("AGORA_PROCESS_ROLE") == "collector", "Set AGORA_PROCESS_ROLE=collector to start the collector")
            require(getattr(settings, "HUEY", None), "The collector worker requires REDIS_URL")
            # Existing currents can belong to an integration that is disabled.
            with transaction.atomic(using=ALIAS), connection.cursor() as cursor:
                retire_exchange_rates(cursor, timezone.now())
        finally:
            connection.close()
        enabled = sum(1 for _, on in integrations if on)
        if enabled:
            self.log(f"collector started with {enabled} enabled integrations")
        else:
            self.log(f"collector started with {len(integrations)} disabled integrations")
        # Keep a planner available when one integration is still on the network.
        call_command("run_huey", workers=max(2, min(enabled, max_threads)), worker_type="thread")

    def log(self, message):
        self.stdout.write(message)
        self.stdout.flush()
