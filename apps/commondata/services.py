"""Tenant-owner configuration for integrations staged during Phase A."""
from collections import defaultdict
from collections.abc import Mapping
import json
import time
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections, transaction
from psycopg import sql
from psycopg.types.json import Jsonb

from apps.access import services as access
from apps.commondata.capture_health import (
    CAPTURE_HEALTH_NOTE,
    capture_totals,
    collector_api_badge as collector_api_badge,
    list_capture_health,
    note_staged_read,
    staged_dataset_names,
)
from apps.commondata.collector.errors import NotConfigured as NotConfigured
from apps.commondata.collector.errors import PollError as PollError
from apps.commondata.collector.heartbeat import beat_badge as beat_badge
from apps.commondata.collector.heartbeat import effective_cadence, read_beat
from apps.commondata.collector.scope import scope_values
from apps.commondata.collector.vault import VaultError
from apps.commondata.collector.window import barrier_date as barrier_date
from apps.commondata.collector.website_sites import rows_from_document
from apps.commondata.integration_labels import ENVIRONMENT_SETTINGS, connection_label
from apps.commondata.partner_integrations import (
    PartnerError, change_partner, partner_catalog, scheduler_settings, set_max_threads, set_run_order,
    set_snapshot_schedule, set_system_beat, snapshot_schedule_settings, system_beat,
)
from apps.tenancy import services as tenancy


def website_site_rows(document=None):
    """Resolve a Websites settings document to watched rows, defaulting to the seed."""
    return rows_from_document(document)


def configure_disabled_integration(*, actor, node, integration_key, rbac_domain, target_scope, credential_env,
                                   cadence_seconds=300, timeout_seconds=30, concurrency_limit=1,
                                   rate_limit_per_minute=None):
    """Create or edit an inert integration scoped to an active tenant node."""
    if not (actor.is_authenticated and actor.is_active and node.is_active and node.tenant.is_active
            and access.is_owner(actor, node.tenant)):
        raise PermissionDenied
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            INSERT INTO public.collector_integration
                (integration_key, org_node_id, rbac_domain, target_scope, credential_env,
                 cadence_seconds, timeout_seconds, concurrency_limit, rate_limit_per_minute)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (integration_key) DO UPDATE SET
                rbac_domain = EXCLUDED.rbac_domain, target_scope = EXCLUDED.target_scope,
                credential_env = EXCLUDED.credential_env, cadence_seconds = EXCLUDED.cadence_seconds,
                timeout_seconds = EXCLUDED.timeout_seconds, concurrency_limit = EXCLUDED.concurrency_limit,
                rate_limit_per_minute = EXCLUDED.rate_limit_per_minute
            WHERE NOT collector_integration.enabled AND collector_integration.org_node_id = EXCLUDED.org_node_id
            RETURNING integration_key
        """, (integration_key, node.pk, rbac_domain, Jsonb(target_scope), None if credential_env is None else [credential_env], cadence_seconds,
              timeout_seconds, concurrency_limit, rate_limit_per_minute))
        if cursor.fetchone() is None:
            raise PermissionDenied


LEGACY_DOMAIN_KEYS = {
    "operational": "operations",
    "financial": "finance",
    "people": "human_resources",
}


def _grant_anchors(claims):
    units = set()
    for domain, verbs in claims.items():
        if not isinstance(domain, str) or not domain or not isinstance(verbs, Mapping):
            continue
        domain = LEGACY_DOMAIN_KEYS.get(domain, domain)
        for verb, nodes in verbs.items():
            if verb not in ("create", "read", "update", "delete") or not isinstance(nodes, list):
                continue
            for node in nodes:
                try:
                    node_id = UUID(str(node))
                except ValueError:
                    continue
                units.add((domain, verb, node_id))
    return units


def resolve_grants(claims):
    """Expand verified D6 anchors to immutable (domain, verb, node UUID) tuples."""
    anchors = _grant_anchors(claims)
    if not anchors:
        return frozenset()

    graph = {node: (parent, tenant) for node, parent, tenant in tenancy.active_graph()}
    children = defaultdict(list)
    for node, (parent, tenant) in graph.items():
        if parent in graph and graph[parent][1] == tenant:
            children[parent].append(node)

    grants = set()
    for domain, verb, anchor in anchors:
        pending = [anchor] if anchor in graph else []
        while pending:
            node = pending.pop()
            unit = (domain, verb, node)
            if unit not in grants:
                grants.add(unit)
                pending.extend(children[node])
    return frozenset(grants)


def bind_fact_grants(cursor, claims):
    """Bind verified D6 anchors inside the shared-view connection's request transaction."""
    bound = {}
    for domain, verb, node_id in sorted(_grant_anchors(claims)):
        bound.setdefault(domain, {}).setdefault(verb, []).append(str(node_id))
    cursor.execute(
        "SELECT set_config('app.fact_grants', %s, true), set_config('app.public_only', 'false', true)",
        (json.dumps(bound),),
    )


def moab_read_grants(actor):
    """Resolve the actor's Moab D6 claims within the deployment tenant."""
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return frozenset()
    claims = access.integration_department_claims(actor, tenant)
    return resolve_grants({code: {"read": verbs.get("read", [])} for code, verbs in claims.items()})


def _bind_department_grants(cursor, grants):
    claims = {}
    for domain, verb, node in grants:
        if verb == "read":
            claims.setdefault(domain, {"read": []})["read"].append(str(node))
    cursor.execute("SELECT set_config('app.department_grants', %s, true)", (json.dumps(claims),))


def moab_integration_keys(grants, *, actor=None, enabled_only=False):
    """Read catalog metadata the viewer may see.

    The tenant owner can read an integration that has no home department.
    Anyone else needs a read grant for that home department at the integration's
    node. ``actor`` is the owner check for callers that pass domain grants
    instead of department claims.
    """
    tenant = tenancy.deployment_tenant()
    if not tenant or not tenant.is_active:
        return frozenset()
    nodes = {node for node, _, owner in tenancy.active_graph() if owner == tenant.pk}
    owner = (
        actor is not None and actor.is_authenticated and actor.is_active
        and access.is_owner(actor, tenant)
    )
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            SELECT integration_key, org_node_id, department_code
            FROM public.collector_integration
            WHERE org_node_id = ANY(%s::uuid[]) AND (enabled OR NOT %s)
        """, (list(nodes), enabled_only))
        return frozenset(
            key for key, node, department in cursor.fetchall()
            if owner or ("*", "read", node) in grants or (department, "read", node) in grants
        )


def integration_labels(names):
    """Qualify labels for the requested keys using their current connection."""
    keys = ENVIRONMENT_SETTINGS.keys() & names.keys()
    if not keys:
        return names
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            SELECT integration_key, settings FROM public.collector_integration
            WHERE integration_key = ANY(%s)
        """, (sorted(keys),))
        labels = {key: connection_label(key, names[key], document) for key, document in cursor.fetchall()}
    return {**names, **labels}


def collector_datasets():
    """Datasets each registered poller declares in ``DATASETS``."""
    from apps.commondata.collector.catalog import datasets

    return datasets()


def quickbooks_record_payload(integration, payload):
    """Identity-bearing child of a wrapped QuickBooks record.

    The record-date gate unwraps the same way (``admits_record_date``): no
    top-level Id, and exactly one nested object that carries an Id. Both
    QuickBooks keys resolve through the poller registry, which is how the gate
    picks the unwrapper.
    """
    if not isinstance(payload, dict) or payload.get("Id") not in (None, ""):
        return payload
    from apps.commondata.collector.pollers import REGISTRY

    child = REGISTRY[integration]._wrapper_child(payload)
    if child is None:
        return payload
    return child[1]


def collector_emission():
    """What each poller emits, next to the datasets it declares.

    ``emitted`` is every dataset name ``poll`` can pass to ``Record``.
    ``declared`` is that poller's ``DATASETS``. ``unread`` lists dataset
    expressions the scan could not resolve.
    """
    from apps.commondata.collector.catalog import datasets
    from apps.commondata.collector.emitted import emitted_datasets
    from apps.commondata.collector.pollers import REGISTRY

    declared = datasets()
    found = {}
    for key, module in REGISTRY.items():
        emitted, unread = emitted_datasets(module)
        found[key] = {
            "emitted": frozenset(emitted),
            "declared": frozenset(declared.get(key, ())),
            "unread": tuple(unread),
        }
    return found


def _fact_read_nodes(grants):
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return set()
    nodes = {node for node, _, owner in tenancy.active_graph() if owner == tenant.pk}
    nodes.intersection_update(node for _, verb, node in grants if verb == "read")
    if not nodes:
        return set()
    return nodes


def moab_website_facts(*, dataset, since, grants, latency_only=False, history=False, fields=None):
    """Read Website observations through the shared role."""
    if dataset not in {"dns", "tls", "http", "app", "verdict"} or "moab_ro" not in connections:
        return []
    nodes = _fact_read_nodes(grants)
    if not nodes:
        return []
    with transaction.atomic(using="moab_ro"), connections["moab_ro"].cursor() as cursor:
        _bind_department_grants(cursor, grants)
        started = time.monotonic()
        if latency_only and fields is None:
            fields = ("state", "latency_ms")
        projection = _fact_projection(fields)
        rank = sql.SQL(""", row_number() OVER (
            PARTITION BY source_record ORDER BY observed_at DESC, id DESC
        ) AS newest""") if not history else sql.SQL("")
        latest = sql.SQL("WHERE newest = 1") if not history else sql.SQL("")
        cursor.execute(
            sql.SQL("""WITH observations AS (
                   SELECT source_record, observed_at, staged_at, id, payload{rank}
                   FROM public.v_shared_facts
                   WHERE integration_key = 'websites' AND dataset = %s AND rbac_domain = 'operations'
                     AND org_node_id = ANY(%s::uuid[]) AND observed_at >= %s
                     AND (%s OR NOT %s OR payload->>'latency_ms' IS NOT NULL)
               )
               SELECT source_record, observed_at, staged_at, {projection}
               FROM observations
               {latest}
               ORDER BY observed_at, id""").format(rank=rank, projection=projection, latest=latest),
            (dataset, sorted(nodes), since, history, latency_only),
        )
        fetched = cursor.fetchall()
        latency_ms = int((time.monotonic() - started) * 1000)
    note_staged_read("websites", latency_ms)
    return [(record, observed, staged, json.loads(payload) if isinstance(payload, str) else payload)
            for record, observed, staged, payload in fetched]


def _fact_projection(fields):
    if fields is None:
        return sql.SQL("payload")
    # Return only requested paths, keyed by their dotted names for the adapter.
    args = []
    for field in fields:
        args.extend((sql.Literal(field), sql.SQL("payload #> {}::text[]").format(sql.Literal(field.split(".")))))
    return sql.SQL("jsonb_build_object({})").format(sql.SQL(", ").join(args))


def moab_website_history(*, sites, since, grants, select, keys, payload_needed, predicate, params, order_by, limit):
    """Read a bounded history page and the freshness of the whole watched series.

    Only metadata and scalar filter/order keys enter the materialized CTE. Wide
    payloads are looked up by id after the limit, when a selected field needs one.
    """
    if not sites or "moab_ro" not in connections or not (nodes := _fact_read_nodes(grants)):
        return [], 0, None
    evidence = sql.SQL("""
        LEFT JOIN LATERAL (
            SELECT payload FROM public.v_shared_facts
            WHERE id = page.id AND observed_at = page.observed_at
            LIMIT 1
        ) AS selected_fact ON true
    """) if payload_needed else sql.SQL("")
    with transaction.atomic(using="moab_ro"), connections["moab_ro"].cursor() as cursor:
        _bind_department_grants(cursor, grants)
        started = time.monotonic()
        cursor.execute(sql.SQL("""
            WITH observations AS MATERIALIZED (
                SELECT f.id, f.observed_at, f.staged_at, s.slug, s.site{keys}
                FROM public.v_shared_facts f
                JOIN unnest(%s::text[], %s::text[]) AS s(slug, site) ON s.slug = f.source_record
                WHERE f.integration_key = 'websites' AND f.dataset = 'http'
                  AND f.rbac_domain = 'operations' AND f.org_node_id = ANY(%s::uuid[])
                  AND f.observed_at >= %s
            ), latest AS (
                SELECT DISTINCT ON (slug) observed_at, staged_at, first_observed, first_id
                FROM (
                    SELECT slug, id, observed_at, staged_at,
                           first_value(observed_at) OVER first_probe AS first_observed,
                           first_value(id) OVER first_probe AS first_id
                    FROM observations
                    WINDOW first_probe AS (PARTITION BY slug ORDER BY observed_at, id)
                ) probes
                ORDER BY slug, observed_at DESC, id DESC
            ), freshness AS (
                SELECT observed_at AS source_observed, staged_at AS source_staged FROM latest
                ORDER BY observed_at, first_observed, first_id LIMIT 1
            ), page AS (
                SELECT page.*, count(*) OVER () AS total
                FROM observations AS page
                WHERE {predicate}
                ORDER BY {order_by}
                LIMIT %s
            )
            SELECT freshness.source_observed, freshness.source_staged, page.total, {select}
            FROM freshness LEFT JOIN page ON true
            {evidence}
            ORDER BY {order_by}
        """).format(select=select, keys=keys, predicate=predicate, order_by=order_by, evidence=evidence),
            (list(sites), list(sites.values()), sorted(nodes), since, *params, limit))
        fetched = cursor.fetchall()
        latency_ms = int((time.monotonic() - started) * 1000)
    note_staged_read("websites", latency_ms)
    if not fetched:
        return [], 0, None
    observed, staged, total, *_ = fetched[0]
    return [values for _, _, count, *values in fetched if count is not None], total or 0, (observed, staged)


def moab_staged_facts(*, integration, dataset, domain, grants, fields=None):
    """Read the latest settled observation of each source record in scope.

    Current rows come from ``v_shared_current_facts`` (per-source-record pointers
    maintained at stage time). Reading history through ``v_shared_facts`` with
    ``DISTINCT ON`` times out at Home Assistant production volume (#193).
    """
    records, _, _ = moab_staged_page(
        integration=integration, dataset=dataset, domain=domain, grants=grants, fields=fields,
    )
    return records


def moab_staged_page(*, integration, dataset, domain, grants, fields=None, limit=None, exclude_objects_with_only=None):
    if "moab_ro" not in connections or not (nodes := _fact_read_nodes(grants)):
        return [], 0, None
    # Untagged GitHub facts predate wide intake and passed the old intake gate.
    accounts = _github_read_accounts() if integration == "github" else []
    # Check the original object before projection, counting, and LIMIT.
    detail = sql.SQL("")
    params = [integration, dataset, sorted(nodes), accounts, accounts]
    if exclude_objects_with_only == ():
        detail = sql.SQL("AND payload <> '{}'::jsonb")
    elif exclude_objects_with_only:
        detail = sql.SQL("""
                  AND CASE WHEN jsonb_typeof(payload) = 'object'
                           THEN payload = '{}'::jsonb OR payload - %s::text[] <> '{}'::jsonb
                           ELSE true END""")
        params.append(list(exclude_objects_with_only))
    params.extend((domain, limit))
    with transaction.atomic(using="moab_ro"), connections["moab_ro"].cursor() as cursor:
        _bind_department_grants(cursor, grants)
        started = time.monotonic()
        cursor.execute(sql.SQL("""
            WITH visible AS NOT MATERIALIZED (
                SELECT endpoint_id, source_record, observed_at, staged_at, {projection} AS projected, rbac_domain
                FROM public.v_shared_current_facts
                WHERE integration_key = %s AND dataset = %s
                  AND org_node_id = ANY(%s::uuid[])
                  AND (cardinality(%s::text[]) = 0 OR payload->>'_collector_account' IS NULL
                       OR payload->>'_collector_account' = ANY(%s::text[]))
                  {detail}
            ), chosen_domain AS (
                SELECT rbac_domain FROM visible
                ORDER BY (rbac_domain = %s) DESC, endpoint_id, source_record
                LIMIT 1
            ), page AS (
                SELECT source_record, observed_at, staged_at, projected, endpoint_id,
                       count(*) OVER () AS total, max(staged_at) OVER () AS newest_stage
                FROM visible JOIN chosen_domain USING (rbac_domain)
                ORDER BY endpoint_id, source_record
                LIMIT %s
            )
            SELECT source_record, observed_at, staged_at, projected, total, newest_stage
            FROM page
            ORDER BY endpoint_id, source_record
        """).format(projection=_fact_projection(fields), detail=detail), params)
        fetched = cursor.fetchall()
        latency_ms = int((time.monotonic() - started) * 1000)
    note_staged_read(integration, latency_ms)
    if not fetched:
        return [], 0, None
    records = [(record, observed, staged, json.loads(payload) if isinstance(payload, str) else payload)
               for record, observed, staged, payload, _, _ in fetched]
    return records, fetched[0][4], fetched[0][5]


def _github_read_accounts():
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("SELECT target_scope FROM public.collector_integration WHERE integration_key = 'github'")
        row = cursor.fetchone()
    return scope_values(_scope_document(row[0]), "account") if row else []


def _scope_document(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _named_bindings(raw):
    """account, site, or project keys that name at least one identity."""
    named = set()
    for key in ("account", "site", "project"):
        value = _scope_document(raw).get(key)
        if value in (None, ""):
            continue
        items = value if isinstance(value, (list, tuple)) else [value]
        if any(item not in (None, "") for item in items):
            named.add(key)
    return named


def moab_publication(integration):
    """The latest finished collection and which identities its target scope names.

    The app role reads these tables. moab_ro cannot. A missing row is an unpublished integration.
    """
    empty = {"outcome": None, "error_class": None, "finished_at": None, "cadence_seconds": 0, "bindings": set()}
    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return empty
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT run.outcome, run.error_class, run.finished_at, integration.cadence_seconds,
                   integration.cadence_mode, integration.aligned_beat_seconds, integration.target_scope
            FROM public.collector_integration AS integration
            LEFT JOIN LATERAL (
                SELECT outcome, error_class, finished_at
                FROM public.collector_run
                WHERE integration_key = integration.integration_key AND finished_at IS NOT NULL
                ORDER BY finished_at DESC, id DESC
                LIMIT 1
            ) AS run ON true
            WHERE integration.integration_key = %s
        """, (integration,))
        row = cursor.fetchone()
        beat = read_beat(cursor) if row is not None else None
    if row is None:
        return empty
    outcome, error_class, finished_at, cadence, mode, aligned, scope = row
    return {
        "outcome": outcome, "error_class": error_class, "finished_at": finished_at,
        "cadence_seconds": effective_cadence(mode, cadence, aligned, beat),
        "bindings": _named_bindings(scope),
    }


def moab_has_settled_facts(integration, dataset=None):
    """Whether any settled fact is stored for this integration, or for one dataset of it."""
    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return False
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT EXISTS (
                SELECT 1
                FROM public.facts_fact AS fact
                JOIN public.facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = %s
                  AND fact.state = 'settled' AND fact.marker <> 'tombstone'
                  AND (%s::text IS NULL OR endpoint.dataset = %s)
            )
        """, (integration, dataset, dataset))
        return bool(cursor.fetchone()[0])


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def add_department(*, actor, tenant, name):
    access.require_department_owner(actor, tenant)
    name = name.strip()
    if not name:
        raise access.PolicyDenied("invalid", "Enter a department name.")
    code = uuid4().hex
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("INSERT INTO public.tenant_department (tenant_id, code, name) VALUES (%s, %s, %s)",
                       (tenant.pk, code, name))
    access.record_audit("department.add", actor=actor, tenant=tenant, after={"code": code, "name": name})
    return code


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def remove_department(*, actor, tenant, code):
    access.require_department_owner(actor, tenant)
    access.lock_department(tenant, code)
    users = access.department_has_grants(tenant, code)
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            SELECT EXISTS (SELECT FROM public.collector_integration
                           WHERE department_tenant_id = %s AND department_code = %s)
        """, (tenant.pk, code))
        integrations, = cursor.fetchone()
        if users or integrations:
            assignments = "user grants and integrations" if users and integrations else (
                "user grants" if users else "integrations"
            )
            raise access.PolicyDenied("department_in_use", f"This department still has assigned {assignments}.")
        cursor.execute("DELETE FROM public.tenant_department WHERE tenant_id = %s AND code = %s RETURNING name",
                       (tenant.pk, code))
        name, = cursor.fetchone()
    access.record_audit("department.remove", actor=actor, tenant=tenant, before={"code": code, "name": name})


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def assign_integration_department(*, actor, tenant, integration_key, code):
    """Assign the home department of an existing integration within its tenant."""
    access.require_department_owner(actor, tenant)
    access.lock_department(tenant, code)
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_integration i
            SET department_tenant_id = n.tenant_id, department_code = %s
            FROM public.tenancy_orgnode n
            WHERE n.id = i.org_node_id AND n.tenant_id = %s AND i.integration_key = %s
        """, (code, tenant.pk, integration_key))
        if not cursor.rowcount:
            raise access.PolicyDenied("unknown_integration", "Choose an existing integration.")
    access.record_audit("integration.department", actor=actor, tenant=tenant,
                        after={"integration": integration_key, "department": code})


def integration_tune_rows(connection):
    """Collector rows a deployed bakeoff may inspect.

    Credential ciphertext stays in the vault. The row lists credential and setting
    names that are still missing, and the stored non-secret settings.
    """
    from apps.commondata.collector import vault
    from apps.commondata.partner_integrations import CATALOG, _document

    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT integration_key, enabled, tune_state, COALESCE(department_code, ''), settings
            FROM public.collector_integration
            ORDER BY integration_key
        """)
        stored_rows = cursor.fetchall()
        rows = []
        for key, enabled, tune_state, department, document in stored_rows:
            if key not in CATALOG:
                continue
            credentials, fields, domain = CATALOG[key]
            names = vault.credential_names(credentials)
            stored = set(vault.stored_credentials(cursor, key, names)) if names else set()
            settings_doc = _document(document) or {}
            if not isinstance(settings_doc, dict):
                settings_doc = {}
            missing_credentials, missing_settings = _tune_gaps(key, names, stored, settings_doc, fields)
            rows.append({
                "key": key,
                "enabled": bool(enabled),
                "tune_state": tune_state or "never",
                "department": department,
                "catalog_department": domain,
                "fields": fields,
                "settings": settings_doc,
                "ready": not missing_credentials and not missing_settings,
                "missing_credentials": missing_credentials,
                "missing_settings": missing_settings,
            })
    return rows


def _tune_gaps(key, names, stored, document, fields):
    """Credential and setting names still required before a first enable."""
    from apps.commondata.partner_integrations import OPTIONAL_SETTINGS, _credential_required

    missing_credentials = [
        name for name in names
        if _credential_required(key, name) and name not in stored
    ]
    if key == "unifi_home" and "UNIFI_HOME_API_KEY" not in stored and not {
        "UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD",
    } <= stored:
        missing_credentials = [
            name for name in ("UNIFI_HOME_API_KEY", "UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD")
            if name not in stored
        ]
    missing_settings = [
        name for name in fields
        if name not in OPTIONAL_SETTINGS and not str(document.get(name) or "").strip()
    ]
    return missing_credentials, missing_settings


def system_beat_seconds():
    """Read the same deployment setting as the collector keeper."""
    return system_beat()


def source_http(timeout, *, deadline, clock):
    """The collector's HTTP client, for one source read. The gate stays unbound."""
    from apps.commondata.collector.http import Http
    return Http(timeout=timeout, deadline=deadline, clock=clock)


def source_fact(key, dataset):
    """The capability sentence when this route does not poll the dataset, else None."""
    from apps.commondata.collector.date_bound import fact
    return fact(key, dataset)


def source_reader(key):
    """The live poll for this integration, or None."""
    from apps.commondata.collector.date_bound import reader
    return reader(key)


def resolve_collector_credentials(connection, key, names, environ):
    """Decrypt one collector credential row. This does not stage a fact."""
    from apps.commondata.collector.vault import resolve
    return resolve(connection, key, names, environ)


def quickbooks_credential_names(names):
    """Add the client and vault names a QuickBooks source read resolves."""
    from apps.commondata.collector.pollers.qbo_auth import CLIENT_ENV, KEY_ENV
    return list(dict.fromkeys((*names, *CLIENT_ENV, KEY_ENV)))


def enabled_deployment_integration_keys():
    """Read the deployment's integration configuration without actor grants."""
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return frozenset()
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            SELECT i.integration_key
            FROM public.collector_integration i
            JOIN public.tenancy_orgnode n ON n.id = i.org_node_id
            WHERE n.tenant_id = %s AND i.enabled
        """, (tenant.pk,))
        return frozenset(key for key, in cursor.fetchall())


def wrapped_projection_paths(fields, path):
    """Resolve a staged path through the observed raw wrapper structure."""
    from apps.commondata.collector.declarations import resolve

    return resolve(fields, path, wrapper_relative=True)
