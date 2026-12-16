from django.core.management import BaseCommand, call_command
from django.db import connections, transaction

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
                call_command("migrate", interactive=False)
                with transaction.atomic(using="default"):
                    apply_grants(connection)
                    verify_catalog(connection)
            finally:
                cursor.execute("SELECT pg_advisory_unlock(118, 1)")
