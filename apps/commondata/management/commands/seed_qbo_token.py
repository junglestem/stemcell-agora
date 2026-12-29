import json
import os
import re
import sys

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections
from django.db.utils import ConnectionDoesNotExist

from apps.commondata.collector.errors import PollError
from apps.commondata.collector.pollers.qbo_auth import INTEGRATION_KEYS, KEY_ENV, cipher, validate


class Command(BaseCommand):
    help = "Seed the QuickBooks token store from one Moab token row as JSON on stdin."

    def add_arguments(self, parser):
        parser.add_argument("--database", default="agora_collector")
        parser.add_argument("--integration-key", choices=sorted(INTEGRATION_KEYS), default="quickbooks")

    def handle(self, *, database, integration_key, **options):
        if sys.stdin.isatty():
            raise CommandError("Pipe the Moab token row to stdin")
        try:
            source = json.load(sys.stdin)
            pair = {field: source[field] for field in (
                "system", "access_token", "refresh_token", "access_expires_at", "refresh_expires_at",
            )}
            validate(pair)
            system = re.fullmatch(r"(sandbox|production)-[0-9]{1,32}", pair["system"])
            if system is None:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise CommandError("Invalid QuickBooks seed document") from None
        environment = system[1]
        try:
            ciphertext = cipher(os.environ.get(KEY_ENV, "")).encrypt(json.dumps(pair).encode())
        except PollError as exc:
            raise CommandError(exc.error_class) from None

        try:
            with connections[database].cursor() as cursor:
                cursor.execute("""
                    INSERT INTO collector_secret.oauth_token (integration_key, ciphertext)
                    SELECT integration_key, %s FROM public.collector_integration
                    WHERE integration_key = %s
                      AND COALESCE(settings->>'QBO_ENVIRONMENT', 'sandbox') = %s
                      AND %s || '-' || (settings->>'QBO_REALM_ID') = %s
                    ON CONFLICT (integration_key) DO NOTHING
                """, (ciphertext, integration_key, environment, environment, pair["system"]))
                if cursor.rowcount != 1:
                    raise CommandError(
                        f"Seed refused: {environment} realm does not match or a token row already exists"
                    )
        except (ConnectionDoesNotExist, DatabaseError):
            raise CommandError("QuickBooks token store unavailable") from None
        self.stdout.write("Seeded encrypted QuickBooks token pair")
