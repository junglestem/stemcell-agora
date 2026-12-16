import json
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction
from psycopg.types.json import Jsonb

from apps.commondata.dbroles import require

# Integration key, credential environment names, non-secret setting name, RBAC domain.
INTEGRATIONS = (
    ("proxmox", ("PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"), "PROXMOX_HOST", "operational"),
    ("homeassistant", ("HOMEASSISTANT_TOKEN",), "HOMEASSISTANT_URL", "operational"),
    ("nodered", ("NODERED_USERNAME", "NODERED_PASSWORD"), "NODERED_URL", "operational"),
    ("unifi_home", ("UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD"), "UNIFI_HOME_URL", "operational"),
    ("render", ("RENDER_API_KEY",), "RENDER_OWNER_ID", "operational"),
    ("square", ("SQUARE_ACCESS_TOKEN",), "SQUARE_ENVIRONMENT", "financial"),
    ("plaid", ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN"), "PLAID_ENVIRONMENT", "financial"),
)


class Command(BaseCommand):
    help = "Insert missing Phase A collector integrations in the disabled state."

    def add_arguments(self, parser):
        parser.add_argument("--org-node-id", required=True, type=UUID)
        parser.add_argument("--integration-settings", default="{}", help="JSON object of non-secret setting values by setting name")

    def handle(self, *, org_node_id, **options):
        try:
            values = json.loads(options["integration_settings"])
        except ValueError as exc:
            raise CommandError("--integration-settings must be valid JSON") from exc
        setting_names = {name for _, _, name, _ in INTEGRATIONS}
        require(isinstance(values, dict) and values.keys() <= setting_names
                and all(isinstance(value, str) for value in values.values()),
                "--integration-settings must map recognized non-secret setting names to strings")

        alias = settings.AGORA_DB_ALIAS
        created = 0
        with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
            for key, credentials, setting_name, domain in INTEGRATIONS:
                cursor.execute("""
                    INSERT INTO public.collector_integration
                        (integration_key, enabled, cadence_seconds, org_node_id, rbac_domain, credential_env, settings)
                    VALUES (%s, false, 300, %s, %s, %s, %s)
                    ON CONFLICT (integration_key) DO NOTHING
                """, (key, org_node_id, domain, list(credentials), Jsonb({setting_name: values.get(setting_name)})))
                created += cursor.rowcount
        self.stdout.write(f"Created {created} disabled collector integrations")
