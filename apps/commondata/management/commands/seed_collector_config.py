import json
import os
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction
from psycopg.types.json import Jsonb

from apps.commondata.collector.scope import scope_values
from apps.commondata.collector.website_sites import seed_rows
from apps.commondata.dbroles import require
# Integration key, credential environment names, non-secret setting names, RBAC domain.
# Every row is inserted disabled. ON CONFLICT DO NOTHING leaves an existing row, including its enabled flag, alone.
INTEGRATIONS = (
    ("proxmox", ("PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"), ("PROXMOX_HOST",), "operations"),
    ("homeassistant", ("HOMEASSISTANT_TOKEN",), ("HOMEASSISTANT_URL",), "operations"),
    ("unifi_home", ("UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD", "UNIFI_HOME_API_KEY"), ("UNIFI_HOME_URL",), "operations"),
    ("render", ("RENDER_API_KEY",), ("RENDER_OWNER_ID",), "operations"),
    ("square", ("SQUARE_ACCESS_TOKEN",), ("SQUARE_ENVIRONMENT", "SQUARE_LOCATION_IDS"), "finance"),
    ("plaid", ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN"), ("PLAID_ENVIRONMENT", "PLAID_ITEM_ID"), "finance"),
    ("plaid_demo", ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN"), ("PLAID_ENVIRONMENT", "PLAID_ITEM_ID"), "finance"),
    ("github", ("GITHUB_TOKEN",), (), "operations"),
    ("godaddy", ("GODADDY_API_KEY", "GODADDY_API_SECRET"), (), "operations"),
    ("porkbun", ("PORKBUN_API_KEY", "PORKBUN_SECRET_API_KEY"), (), "operations"),
    ("grafana", ("GRAFANA_READ_TOKEN",), ("GRAFANA_URL",), "operations"),
    ("websites", (), (), "operations"),
    ("quickbooks", ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET", "COLLECTOR_VAULT_KEY"), ("QBO_REALM_ID", "QBO_ENVIRONMENT", "QBO_TIME_ZONE"), "finance"),
    ("quickbooks_demo", ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET", "COLLECTOR_VAULT_KEY"), ("QBO_REALM_ID", "QBO_ENVIRONMENT", "QBO_TIME_ZONE"), "finance"),
    # GA4. The property list and the service-account key are not seeded. The row stays disabled
    # until an operator sets GA_PROPERTY_IDS and the key path.
    ("analytics", ("GOOGLE_APPLICATION_CREDENTIALS",), ("GA_PROPERTY_IDS",), "sales_marketing"),
    ("meta", ("META_SYSTEM_USER_TOKEN",), ("META_ENVIRONMENT",), "sales_marketing"),
)
DEFAULT_SETTINGS = {
    "GRAFANA_URL": "https://junglestem.grafana.net/",
    "QBO_ENVIRONMENT": "sandbox",
}
SCOPE_SETTINGS = {
    "quickbooks": ("account", "QBO_REALM_ID"),
    "quickbooks_demo": ("account", "QBO_REALM_ID"),
    "plaid": ("account", "PLAID_ITEM_ID"),
    "plaid_demo": ("account", "PLAID_ITEM_ID"),
    "square": ("site", "SQUARE_LOCATION_IDS"),
    "render": ("account", "RENDER_OWNER_ID"),
}


def bind_scope(key, document, current=None):
    scope = dict(current or {})
    if key == "github" and not scope_values(scope, "account"):
        scope["account"] = ["junglestem"]
    if key == "grafana":
        return _bind_grafana_scope(scope)
    if key in {"plaid", "plaid_demo"}:
        return _bind_plaid_scope(scope, document)
    if key not in SCOPE_SETTINGS:
        return scope
    dimension, name = SCOPE_SETTINGS[key]
    value = document.get(name)
    if not isinstance(value, str) or not value.strip():
        return scope
    existing = scope_values(scope, dimension)
    if not existing:
        identities = value.split(",") if key == "square" else [value]
        identities = list(dict.fromkeys(item.strip() for item in identities if item.strip()))
        if identities:
            scope[dimension] = identities
    return scope


def _bind_plaid_scope(scope, document):
    """``PLAID_ITEMS`` is the account list. A legacy id fills only an empty binding."""
    from apps.commondata.collector.pollers.plaid import explicit_items, item_ids

    identities = item_ids(document)
    if explicit_items(document):
        if identities:
            scope["account"] = identities
        return scope
    if identities and not scope_values(scope, "account"):
        scope["account"] = identities
    return scope


def _bind_grafana_scope(scope):
    """The token is the gate. A project allow-list, including the old airport groups, is a staging cut."""
    scope.pop("project", None)
    return scope


def scrub_settings(key, document):
    """Drop leftover Influx settings. That intake stays cut."""
    if key != "grafana" or not isinstance(document, dict):
        return document
    return {name: value for name, value in document.items() if not str(name).startswith("INFLUX_")}


def integration_settings(raw):
    try:
        values = json.loads(raw)
    except ValueError as exc:
        raise CommandError("--integration-settings must be valid JSON") from exc
    setting_names = {name for _, _, names, _ in INTEGRATIONS for name in names}
    require(isinstance(values, dict) and values.keys() <= setting_names
            and all(isinstance(value, str) for value in values.values()),
            "--integration-settings must map recognized non-secret setting names to strings")

    return values


def scope_environment():
    return {name: os.environ[name] for _, name in SCOPE_SETTINGS.values()
            if os.environ.get(name, "").strip()}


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
        values = scope_environment() | integration_settings(options["integration_settings"])

        alias = settings.AGORA_DB_ALIAS
        created = 0
        with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
            for key, credentials, names, domain in INTEGRATIONS:
                document = settings_document(names, values)
                if key == "plaid_demo":
                    document["PLAID_ENVIRONMENT"] = "sandbox"
                if key == "quickbooks_demo":
                    document = {"QBO_ENVIRONMENT": "sandbox", "QBO_REALM_ID": "9341458600290816"}
                if key == "websites":
                    document = {**document, "sites": seed_rows()}
                cadence_mode = "manual" if key in {"plaid_demo", "quickbooks_demo"} else "auto"
                cursor.execute("""
                    INSERT INTO public.collector_integration
                        (integration_key, enabled, cadence_seconds, cadence_mode, org_node_id, rbac_domain,
                         credential_env, settings, target_scope)
                    VALUES (%s, false, 300, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (integration_key) DO NOTHING
                """, (key, cadence_mode, org_node_id, domain, list(credentials), Jsonb(document),
                      Jsonb(bind_scope(key, document))))
                created += cursor.rowcount
        # Dec 22 selections are applied once, by migration 0019, to rows that
        # already existed. A row this command inserts stays untuned so the first
        # enable queues a bakeoff.
        self.stdout.write(f"Created {created} disabled collector integrations")
