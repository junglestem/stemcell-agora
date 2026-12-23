"""Run one queued integration tune on the web database layout.

The collector worker cannot: it has no composer settings, no ``moab_ro`` login,
and owner and assisted-policy reads are routed to its dummy default database.
The deployed web process calls this once a minute. It uses ``AGORA_DB_ALIAS``
(``agora_app`` when ``AGORA_APP_DATABASE_URL`` is set) for the owner, the policy,
and the tune columns, and ``moab_ro`` for staged reads. ``migrate_agora`` has
already applied the schema as ``agora_migrate``.
"""
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connections

from apps.moab.model_bakeoff import run_queued

# Session advisory lock. A second cron minute waits instead of starting another battery.
LOCK_KEY = 118345


class Command(BaseCommand):
    help = "Run one due integration model bakeoff on the web database layout."

    def handle(self, **options):
        alias = settings.AGORA_DB_ALIAS
        connection = connections[alias]
        if not _try_lock(connection):
            self.stdout.write("model bakeoff overlapped")
            return
        try:
            claimed = run_queued(connection, log=self.stdout.write)
        finally:
            _unlock(connection)
        if claimed:
            self.stdout.write(f"model bakeoff ran {claimed}")


def _try_lock(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,))
        return bool(cursor.fetchone()[0])


def _unlock(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
