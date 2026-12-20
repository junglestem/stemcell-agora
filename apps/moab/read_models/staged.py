"""Query schemas for the deployment's staged integration records."""
import logging
from functools import partial
from math import isfinite

from django.db import connections

from apps.commondata import services as shared
from apps.core.services import utcnow

from .. import integrations
from ..entry import INTEGRATION_NAMES
from . import cpanel
from .outcomes import empty_read, settled_source, unavailable

logger = logging.getLogger(__name__)

# Entity -> (collector dataset, allowlisted scalar projections).
# A projection names a public query field, its type and the path in the staged payload.
SURFACES = {
    "analytics": {
        "daily_traffic": ("daily_traffic", "property_id date:dimensions.date sessions:i:metrics.sessions users:i:metrics.totalUsers"),
        "top_page": ("top_page", "property_id page:dimensions.pagePath views:i:metrics.screenPageViews"),
        "traffic_source": ("traffic_source", "property_id source:dimensions.sessionSource medium:dimensions.sessionMedium sessions:i:metrics.sessions"),
    },
    "cpanel": {
        "hosted_domain": ("domain", "name kind"),
        "dns_record": ("dns_record", "domain type name value ttl:i priority:i"),
        "ssl_cert": ("ssl_cert", "domain issuer expires days_to_expiry:i expiry_window"),
        "account_usage": ("account_usage", "id usage:n maximum:n"),
    },
    "github": {
        "repository": ("repository", "name full_name description default_branch private:b"),
        "pull": ("pull", "number:i title state created_at merged_at"),
        "open_count": ("open_count", "number:i"),
        "main_ci": ("main_ci", "conclusion total:i"),
        "merges": ("merges", "count:i"),
    },
    "godaddy": {
        "domain": ("domain", "domain status expires renew_auto:b:renewAuto"),
        "dns_record": ("dns_record", "name type data ttl:i"),
    },
    "homeassistant": {
        "state": ("state", "entity_id state name:attributes.friendly_name unit:attributes.unit_of_measurement last_changed"),
    },
    "nodered": {
        "flow_node": ("flow_node", "id type name label flow:z disabled:b"),
        "flows_revision": ("flows_revision", "revision:rev"),
    },
    "plaid": {
        "account": ("account", "account_id name type subtype current:n:balances.current available:n:balances.available currency:balances.iso_currency_code"),
        "transaction": ("transaction", "transaction_id account_id name date amount:n pending:b currency:iso_currency_code"),
    },
    "porkbun": {
        "domain": ("domain", "domain status expiry_date:expireDate"),
        "dns_record": ("dns_record", "name type content ttl:i"),
    },
    "prism": {
        "sensor_reading": ("prism_sensor", "device field value:n time"),
        "alert_rule": ("grafana_rules", "uid title condition"),
    },
    "proxmox": {
        "cluster_member": ("cluster_status", "name type online:i"),
        "virtual_machine": ("qemu", "vmid:i name status cpu:n mem:i maxmem:i"),
        "container": ("lxc", "vmid:i name status cpu:n mem:i maxmem:i"),
        "storage": ("storage", "storage type used:i total:i avail:i"),
    },
    "quickbooks": {
        "invoice": ("invoice", "id:Id number:DocNumber date:TxnDate due_date:DueDate customer:CustomerRef.name total:n:TotalAmt balance:n:Balance currency:CurrencyRef.value"),
        "payment": ("payment", "id:Id date:TxnDate customer:CustomerRef.name total:n:TotalAmt currency:CurrencyRef.value"),
        "account": ("account", "id:Id name:Name type:AccountType active:b:Active balance:n:CurrentBalance currency:CurrencyRef.value"),
    },
    "render": {
        "service": ("service", "id name type suspended region:serviceDetails.region url:serviceDetails.url"),
        "deploy": ("deploy", "id status created_at:createdAt finished_at:finishedAt commit:commit.id"),
    },
    "square": {
        "payment": ("payments", "id status location_id created_at amount_minor:i:amount_money.amount currency:amount_money.currency"),
        "order": ("orders", "id state location_id created_at total_minor:i:total_money.amount currency:total_money.currency"),
        "subscription": ("subscriptions", "id status location_id start_date"),
        "payout": ("payouts", "id status location_id arrival_date amount_minor:i:amount_money.amount currency:amount_money.currency"),
    },
    "unifi_home": {
        "site": ("site", "id name"),
        "device": ("device", "id name model state"),
        "client": ("client", "id name type"),
    },
}
DOMAINS = {"analytics": "sales_marketing", "plaid": "finance", "quickbooks": "finance", "square": "finance"}
SCHEMA_NOTES = {
    "github": (
        "For how many PRs are currently open, query open_count and display its staged number. "
        "For the collector's recent merge count, query merges and display its staged count. "
        "Filter source_record by the repository slug (the name without the owner) for either count. "
        "In a StatTile or Kpi, use sum on the numeric field, never count the rows. "
        "Use pull for individual PR details. It includes retained historical PRs and cannot answer either count.",
    ),
    "homeassistant": (
        "Device-related readings are represented by state rows, one per Home Assistant entity. "
        "Use state for a device overview with entity_id, name (friendly name), and state (current value). "
        "A physical device can expose multiple entities, and the Home Assistant device registry is not staged.",
    ),
}
TYPES = {"i": "integer", "n": "decimal", "b": "boolean", "s": "string"}


def _fields(spec):
    for item in spec.split():
        parts = item.split(":")
        name = parts[0]
        kind = parts[1] if len(parts) == 3 or (len(parts) == 2 and parts[1] in TYPES) else "s"
        path = parts[-1] if len(parts) == 3 or (len(parts) == 2 and parts[1] not in TYPES) else name
        yield integrations.Field(name, TYPES[kind], name.replace("_", " ").capitalize()), path


def _value(payload, path, kind):
    for part in path.split("."):
        payload = payload.get(part) if isinstance(payload, dict) else None
    if kind == "string":
        return str(payload) if type(payload) in (str, int, float) else None
    if kind == "boolean":
        return payload if type(payload) is bool else None
    if type(payload) not in (str, int, float):
        return None
    try:
        number = int(payload) if kind == "integer" else float(payload)
        return number if isfinite(number) else None
    except (ValueError, OverflowError):
        return None


def _readable(key, scope):
    return key in scope.integration_keys and "moab_ro" in connections


def _payload_rows(key, dataset, record, payload, now):
    if key == "unifi_home" and dataset == "device" and isinstance(payload, dict):
        # Both UniFi APIs stage raw device records under the same dataset.
        state = _value(payload, "state", "string")
        if state is not None:
            state = state.strip().lower()
            state = {"0": "offline", "1": "online"}.get(state, state)
        return ({**payload, "id": payload.get("id") or payload.get("_id"), "state": state},)
    if key == "cpanel" and dataset == "dns_record":
        return cpanel.dns_rows(record, payload)
    if key == "cpanel" and dataset == "ssl_cert":
        return cpanel.cert_rows(payload, now.date())
    if dataset != "grafana_rules":
        return (payload,)
    if isinstance(payload, list):
        return payload  # Grafana provisioning API.
    return (
        rule["grafana_alert"] for groups in payload.values() if isinstance(groups, list)
        for group in groups if isinstance(group, dict)
        for rule in (group.get("rules") or ())
        if isinstance(rule, dict) and isinstance(rule.get("grafana_alert"), dict)
    )


def _stored(key, dataset, scope):
    """Latest rows on the integration's domain, then on any other domain this viewer can read."""
    primary = DOMAINS.get(key, "operations")
    return shared.moab_staged_facts(
        integration=key, dataset=dataset, domain=primary, grants=scope.fact_grants,
    )


def _read(key, entity, scope):
    name = INTEGRATION_NAMES.get(key, key)
    dataset = SURFACES[key][entity][0] if entity in SURFACES[key] else entity
    if not _readable(key, scope) or entity not in SURFACES[key]:
        return integrations.EntityRead([], unavailable(key, dataset, f"{name} is not available."))
    try:
        return _project(key, entity, scope, name, dataset)
    except Exception as exc:
        logger.exception("staged read failed for %s.%s", key, dataset)
        return integrations.EntityRead([], unavailable(
            key, dataset, f"{name} could not be read ({type(exc).__name__}).",
        ))


def _project(key, entity, scope, name, dataset):
    dataset, spec = SURFACES[key][entity]
    records = _stored(key, dataset, scope)
    if not records:
        return empty_read(key, dataset, name)
    now = utcnow()
    fields = tuple(_fields(spec))
    rows = [
        {"source_record": record, **{field.name: _value(row, path, field.type) for field, path in fields}}
        for record, _, _, payload in records for row in _payload_rows(key, dataset, record, payload, now)
    ]
    # Current pointers can retain historical records. The latest stage is when
    # this dataset last received verified facts, even if their payloads are old.
    staged = max(staged for _, _, staged, _ in records)
    publication = shared.moab_publication(key)
    return integrations.EntityRead(rows, settled_source(
        key, dataset, outcome="matched", observed_at=staged.isoformat(), staged_at=staged.isoformat(),
        age_seconds=max(0, int((now - staged).total_seconds())),
        cadence_seconds=publication["cadence_seconds"],
    ))


def register():
    for key, surface in SURFACES.items():
        name = INTEGRATION_NAMES[key]
        schema = integrations.Schema(entities=tuple(
            integrations.Entity(entity, f"{name} {entity.replace('_', ' ')} records staged by the collector.",
                                (integrations.Field("source_record", "string", "Collector record identifier."),
                                 *(field for field, _ in _fields(spec))),
                                currency_field="currency" if key in {"plaid", "quickbooks"} and
                                any(field.name == "currency" for field, _ in _fields(spec)) else "")
            for entity, (_, spec) in surface.items()
        ), notes=(
            "Reads the latest settled observation of each record. Dataset freshness follows the latest verification.",
            *SCHEMA_NOTES.get(key, ()),
        ))
        integrations.register(integrations.Integration(
            key=key, display_name=name, domain=DOMAINS.get(key, "devops"),
            description=f"Staged {name} data", schema=schema,
            read=partial(_read, key), can_read=partial(_readable, key),
        ))
