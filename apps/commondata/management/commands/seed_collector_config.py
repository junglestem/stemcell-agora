import json
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction
from psycopg.types.json import Jsonb

from apps.commondata.dbroles import require

# Integration key, credential environment names, non-secret setting names, RBAC domain.
# Every row is inserted disabled. ON CONFLICT DO NOTHING leaves an existing row, including its enabled flag, alone.
INTEGRATIONS = (
    ("proxmox", ("PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"), ("PROXMOX_HOST",), "operations"),
    ("homeassistant", ("HOMEASSISTANT_TOKEN",), ("HOMEASSISTANT_URL",), "operations"),
    ("nodered", ("NODERED_USERNAME", "NODERED_PASSWORD"), ("NODERED_URL",), "operations"),
    ("unifi_home", ("UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD", "UNIFI_HOME_API_KEY"), ("UNIFI_HOME_URL",), "operations"),
    ("render", ("RENDER_API_KEY",), ("RENDER_OWNER_ID",), "operations"),
    ("square", ("SQUARE_ACCESS_TOKEN",), ("SQUARE_ENVIRONMENT",), "finance"),
    ("plaid", ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN"), ("PLAID_ENVIRONMENT",), "finance"),
    ("github", ("GITHUB_TOKEN",), (), "operations"),
    ("godaddy", ("GODADDY_API_KEY", "GODADDY_API_SECRET"), (), "operations"),
    ("porkbun", ("PORKBUN_API_KEY", "PORKBUN_SECRET_API_KEY"), (), "operations"),
    ("prism", ("INFLUX_PRISM_READ_TOKEN", "GRAFANA_READ_TOKEN"),
     ("INFLUX_URL", "INFLUX_ORG", "INFLUX_PRISM_BUCKET", "GRAFANA_URL"), "operations"),
    ("websites", (), (), "operations"),
    ("quickbooks", ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET", "COLLECTOR_VAULT_KEY"), ("QBO_REALM_ID", "QBO_ENVIRONMENT", "QBO_TIME_ZONE"), "finance"),
    # GA4. The property list and the service-account key are not seeded. The row stays disabled
    # until an operator sets GA_PROPERTY_IDS and the key path.
    ("analytics", ("GOOGLE_APPLICATION_CREDENTIALS",), ("GA_PROPERTY_IDS",), "sales_marketing"),
    # cPanel. The token is the credential. The host and the account name are settings.
    ("cpanel", ("CPANEL_TOKEN",), ("CPANEL_HOST", "CPANEL_USER"), "operations"),
)
DEFAULT_SETTINGS = {
    "INFLUX_PRISM_BUCKET": "stemcell-moab-prism",
    "GRAFANA_URL": "https://junglestem.grafana.net/",
    "QBO_ENVIRONMENT": "sandbox",
}
# Upstream identities known at seed time. A site, account, or Grafana folder chosen per deployment
# stays {}. The Influx bucket is the one PRISM project known here. GitHub's poller only ever emits
# the junglestem account, so that account is named here; an empty scope would drop every repository
# before it is stored. A Grafana binding is "<folder>/PRISM Alerts" or a rule uid. The folder is a
# title or full path; the poll resolves it to one folder UID before it reads rules. The group name
# alone matches every airport folder, so it is not seeded. An existing row is not rewritten.
TARGET_SCOPE = {
    "github": {"account": ["junglestem"]},
    "prism": {"project": ["stemcell-moab-prism"]},
}


def settings_document(names, values):
    """One setting name keeps a null when the value was not supplied. Empty names stay an empty object."""
    if not names:
        return {}
    if len(names) == 1 and names[0] not in DEFAULT_SETTINGS:
        return {names[0]: values.get(names[0])}
    document = {}
    for name in names:
        if name in values:
            document[name] = values[name]
        elif name in DEFAULT_SETTINGS:
            document[name] = DEFAULT_SETTINGS[name]
    return document


class Command(BaseCommand):
    help = "Insert missing collector integrations in the disabled state."

    def add_arguments(self, parser):
        parser.add_argument("--org-node-id", required=True, type=UUID)
        parser.add_argument("--integration-settings", default="{}", help="JSON object of non-secret setting values by setting name")

    def handle(self, *, org_node_id, **options):
        try:
            values = json.loads(options["integration_settings"])
        except ValueError as exc:
            raise CommandError("--integration-settings must be valid JSON") from exc
        setting_names = {name for _, _, names, _ in INTEGRATIONS for name in names}
        require(isinstance(values, dict) and values.keys() <= setting_names
                and all(isinstance(value, str) for value in values.values()),
                "--integration-settings must map recognized non-secret setting names to strings")

        alias = settings.AGORA_DB_ALIAS
        created = 0
        with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
            for key, credentials, names, domain in INTEGRATIONS:
                cursor.execute("""
                    INSERT INTO public.collector_integration
                        (integration_key, enabled, cadence_seconds, org_node_id, rbac_domain, credential_env, settings,
                         target_scope)
                    VALUES (%s, false, 300, %s, %s, %s, %s, %s)
                    ON CONFLICT (integration_key) DO NOTHING
                """, (key, org_node_id, domain, list(credentials), Jsonb(settings_document(names, values)),
                      Jsonb(TARGET_SCOPE.get(key, {}))))
                created += cursor.rowcount
        self.stdout.write(f"Created {created} disabled collector integrations")
