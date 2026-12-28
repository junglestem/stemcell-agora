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
    ("nodered", ("NODERED_USERNAME", "NODERED_PASSWORD"), ("NODERED_URL",), "operations"),
    ("unifi_home", ("UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD", "UNIFI_HOME_API_KEY"), ("UNIFI_HOME_URL",), "operations"),
    ("render", ("RENDER_API_KEY",), ("RENDER_OWNER_ID",), "operations"),
    ("square", ("SQUARE_ACCESS_TOKEN",), ("SQUARE_ENVIRONMENT", "SQUARE_LOCATION_IDS"), "finance"),
    ("plaid", ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN"), ("PLAID_ENVIRONMENT", "PLAID_ITEM_ID"), "finance"),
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
    "GRAFANA_URL": "https://junglestem.grafana.net/",
    "QBO_ENVIRONMENT": "sandbox",
}
SCOPE_SETTINGS = {
    "quickbooks": ("account", "QBO_REALM_ID"),
    "plaid": ("account", "PLAID_ITEM_ID"),
    "square": ("site", "SQUARE_LOCATION_IDS"),
    "render": ("account", "RENDER_OWNER_ID"),
}
# The pre-#239 project value. It matches no Grafana folder. Seed does not write it, and
# reconcile removes it from project scope instead of authorizing an Influx read.
LEGACY_PRISM_BUCKET = "stemcell-moab-prism"
# junglestem.grafana.net airport folders, enumerated Dec 20, 2026. The poller binds
# "<folder>/<group>", and every airport folder reuses the group "PRISM Alerts", so the
# folder UID is the stable half. GrafanaCloud (G9n53gO4z) and PRISM Dashboards
# (-L-tI0O4z) are not alert folders and are not listed.
PRISM_ALERT_GROUPS = (
    "a19016ec-cda5-4722-92b2-84832321e167/PRISM Alerts",  # Americus Airport
    "c15e31f0-2c74-4014-958a-70891dcf0aa3/PRISM Alerts",  # Athens Airport
    "b94fecfd-ae4d-4070-8009-8e11fb33da9d/PRISM Alerts",  # Carrollton Airport
    "bds90qawzvxtsd/PRISM Alerts",  # Douglas Airport
    "0uKmZ9c4z/PRISM Alerts",  # Eastman Airport
    "c3f25a8f-7e2d-443c-8829-19a65d720afe/PRISM Alerts",  # Perry Airport
    "dc009938-714e-49b7-9276-3df313f4d1bb/PRISM Alerts",  # Rome Airport
    "vicvW9cVz/PRISM Alerts",  # Thomaston Airport
    "f08a015a-798d-4ed7-b979-8a89dfd87d55/PRISM Alerts",  # Tifton Airport
)


def bind_scope(key, document, current=None):
    scope = dict(current or {})
    if key == "github" and not scope_values(scope, "account"):
        scope["account"] = ["junglestem"]
    if key == "prism":
        return _bind_prism_scope(scope, document)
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


def _prism_buckets(document):
    """Bucket names that are not Grafana selectors and must not stay in project scope."""
    dropped = {LEGACY_PRISM_BUCKET}
    bucket = document.get("INFLUX_PRISM_BUCKET") if isinstance(document, dict) else None
    if isinstance(bucket, str) and bucket.strip():
        dropped.add(bucket.strip())
    return dropped


def _bind_prism_scope(scope, document):
    """Nine airport alert groups. The Influx bucket is not a project binding.

    A Grafana selector already on the row is kept. The legacy bucket and any configured
    bucket are removed, so a bucket-only row becomes the groups and a second reconcile
    does not put the bucket back. Missing groups are appended and are not duplicated.
    """
    dropped = _prism_buckets(document)
    existing = [value for value in scope_values(scope, "project") if value not in dropped]
    additions = [group for group in PRISM_ALERT_GROUPS if group not in existing]
    project = [*existing, *additions]
    if project != scope_values(scope, "project"):
        scope["project"] = project
    return scope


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
                if key == "websites":
                    document = {**document, "sites": seed_rows()}
                cursor.execute("""
                    INSERT INTO public.collector_integration
                        (integration_key, enabled, cadence_seconds, org_node_id, rbac_domain, credential_env, settings,
                         target_scope)
                    VALUES (%s, false, 300, %s, %s, %s, %s, %s)
                    ON CONFLICT (integration_key) DO NOTHING
                """, (key, org_node_id, domain, list(credentials), Jsonb(document),
                      Jsonb(bind_scope(key, document))))
                created += cursor.rowcount
        # Dec 22 selections are applied once, by migration 0019, to rows that
        # already existed. A row this command inserts stays untuned so the first
        # enable queues a bakeoff.
        self.stdout.write(f"Created {created} disabled collector integrations")
