from time import sleep

from django.core.management import BaseCommand, call_command
from django.db import OperationalError, connections, transaction
from psycopg.errors import LockNotAvailable

from apps.commondata.dbroles import MIGRATE, apply_grants, require, verify_catalog


class Command(BaseCommand):
    help = "Apply and verify migrations from the isolated deployment job."

    def handle(self, **options):
        connection = connections["default"]
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_role, session_user")
            require(cursor.fetchone() == (MIGRATE, MIGRATE), "Migration job requires the agora_migrate login")
            cursor.execute("SELECT pg_advisory_lock(118, 1)")
            try:
                cursor.execute("SHOW lock_timeout")
                original_timeout, = cursor.fetchone()
                cursor.execute("SELECT set_config('lock_timeout', '10s', false)")
                try:
                    self._migrate_with_retry(connection)
                finally:
                    cursor.execute("SELECT set_config('lock_timeout', %s, false)", (original_timeout,))
            finally:
                cursor.execute("SELECT pg_advisory_unlock(118, 1)")


    def _migrate_with_retry(self, connection):
        attempts = 6
        for attempt in range(1, attempts + 1):
            try:
                call_command("migrate", interactive=False)
                with transaction.atomic(using=connection.alias):
                    apply_grants(connection)
                    verify_catalog(connection)
                return
            except OperationalError as exc:
                if not isinstance(exc.__cause__, LockNotAvailable) or attempt == attempts:
                    raise
                self.stderr.write(f"Migration lock wait timed out (attempt {attempt}/{attempts}). Retrying in 2s.")
                sleep(2)
