import os
from multiprocessing import get_context

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connections

from apps.commondata.collector.heartbeat import read_max_threads
from apps.commondata.collector.source_requests import serve
from apps.commondata.dbroles import require

ALIAS = "agora_collector"


class Command(BaseCommand):
    help = "Run the collector Huey worker and QuickBooks source reader."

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
        finally:
            connection.close()
        require(os.environ.get("AGORA_PROCESS_ROLE") == "collector", "Set AGORA_PROCESS_ROLE=collector to start the collector")
        require(getattr(settings, "HUEY", None), "The collector worker requires REDIS_URL")
        enabled = sum(1 for _, on in integrations if on)
        if enabled:
            self.log(f"collector started with {enabled} enabled integrations")
        else:
            self.log(f"collector started with {len(integrations)} disabled integrations")
        # Keep a planner available when one integration is still on the network.
        # The source HTTP wall-clock timer requires a process main thread.
        context = get_context("spawn")
        stop = context.Event()
        source_reader = context.Process(target=serve, args=(stop,), name="quickbooks-source")
        source_reader.start()
        try:
            call_command("run_huey", workers=max(2, min(enabled, max_threads)), worker_type="thread")
        finally:
            stop.set()
            source_reader.join()

    def log(self, message):
        self.stdout.write(message)
        self.stdout.flush()
