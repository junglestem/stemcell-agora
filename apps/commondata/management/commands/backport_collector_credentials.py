import os

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections, transaction
from django.db.utils import ConnectionDoesNotExist

from apps.commondata.collector import vault
from apps.commondata.collector.pollers.analytics import parse_service_account


class Command(BaseCommand):
    help = "Backport one collector integration's environment credentials into its encrypted store."

    def add_arguments(self, parser):
        parser.add_argument("integration_key")
        parser.add_argument("--database", default="agora_collector")
        parser.add_argument("--rollback", action="store_true")

    def handle(self, *, integration_key, database, rollback, **options):
        try:
            with transaction.atomic(using=database), connections[database].cursor() as cursor:
                cursor.execute("""
                    SELECT credential_env FROM public.collector_integration WHERE integration_key = %s
                """, (integration_key,))
                row = cursor.fetchone()
                if row is None:
                    raise CommandError("Unknown collector integration.")
                names = vault.credential_names(row[0])
                if not names:
                    return
                if rollback:
                    self.rollback(cursor, integration_key)
                else:
                    self.backport(cursor, integration_key, names)
        except (ConnectionDoesNotExist, DatabaseError, ValueError):
            raise CommandError("Collector credential backport could not complete.") from None

    def backport(self, cursor, key, names):
        stored = vault.stored_credentials(cursor, key, names)
        values = {name: vault.legacy_value(name, os.environ) for name in names if name not in stored}
        if not any(values.values()):
            return
        cipher = vault.cipher(os.environ)
        for name, value in values.items():
            if value:
                if name == vault.ANALYTICS_KEY:
                    parse_service_account(value)
                cursor.execute("""
                    INSERT INTO public.collector_credential (integration_key, name, ciphertext, backported)
                    VALUES (%s, %s, %s, true) ON CONFLICT DO NOTHING
                """, (key, name, cipher.encrypt(value.encode())))

    def rollback(self, cursor, key):
        cursor.execute("""
            DELETE FROM public.collector_credential WHERE integration_key = %s AND backported
            RETURNING name
        """, (key,))
        if any(not vault.legacy_value(name, os.environ) for name, in cursor.fetchall()):
            raise CommandError("Restore the legacy environment credentials before rollback.")
