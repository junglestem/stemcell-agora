"""Tenant-owner configuration for integrations staged during Phase A."""
from collections import defaultdict
from collections.abc import Mapping
import json
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections, transaction
from psycopg.types.json import Jsonb

from apps.access import services as access
from apps.tenancy import services as tenancy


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
    grants = resolve_grants(access.moab_domain_claims(actor))
    if not grants:
        return frozenset()
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return frozenset()
    nodes = {node for node, _, owner in tenancy.active_graph() if owner == tenant.pk}
    return frozenset((domain, verb, node) for domain, verb, node in grants
                     if verb == "read" and node in nodes)


def moab_integration_keys(grants, *, enabled_only=False):
    """Read only catalog metadata, filtered by the viewer's D6 read units."""
    tenant = tenancy.deployment_tenant()
    if not tenant or not tenant.is_active:
        return frozenset()
    nodes = {node for node, _, owner in tenancy.active_graph() if owner == tenant.pk}
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            SELECT integration_key, org_node_id, public.fact_domain_key(rbac_domain)
            FROM public.collector_integration
            WHERE org_node_id = ANY(%s::uuid[]) AND (enabled OR NOT %s)
        """, (list(nodes), enabled_only))
        return frozenset(
            key for key, node, domain in cursor.fetchall()
            if (domain, "read", node) in grants
        )


def moab_website_facts(*, dataset, since, read_nodes):
    """Read the deployment's Website facts through the dedicated shared role."""
    if dataset not in {"http", "verdict"} or "moab_ro" not in connections:
        return []
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return []
    nodes = {node for node, _, owner in tenancy.active_graph() if owner == tenant.pk}
    nodes.intersection_update(read_nodes)
    anchors = sorted(nodes)
    if not nodes:
        return []
    with transaction.atomic(using="moab_ro"), connections["moab_ro"].cursor() as cursor:
        bind_fact_grants(cursor, {"operations": {"read": anchors}})
        cursor.execute(
            """SELECT source_record, observed_at, staged_at, payload
               FROM public.v_shared_facts
               WHERE integration_key = 'websites' AND dataset = %s
                 AND rbac_domain = 'operations'
                 AND org_node_id = ANY(%s::uuid[]) AND observed_at >= %s
               ORDER BY observed_at, id""",
            (dataset, sorted(nodes), since),
        )
        return [(record, observed, staged, json.loads(payload) if isinstance(payload, str) else payload)
                for record, observed, staged, payload in cursor.fetchall()]


def moab_staged_facts(*, integration, dataset, domain, grants):
    """Read the latest settled observation of each source record in scope."""
    if "moab_ro" not in connections:
        return []
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return []
    nodes = {node for node, _, owner in tenancy.active_graph() if owner == tenant.pk}
    anchors = sorted(nodes.intersection(node for key, verb, node in grants
                                        if (key, verb) == (domain, "read")))
    if not anchors:
        return []
    with transaction.atomic(using="moab_ro"), connections["moab_ro"].cursor() as cursor:
        bind_fact_grants(cursor, {domain: {"read": anchors}})
        cursor.execute("""
            SELECT DISTINCT ON (endpoint_id, source_record)
                   source_record, observed_at, staged_at, payload
            FROM public.v_shared_facts
            WHERE integration_key = %s AND dataset = %s AND rbac_domain = %s
              AND org_node_id = ANY(%s::uuid[])
            ORDER BY endpoint_id, source_record, observed_at DESC, id DESC
        """, (integration, dataset, domain, anchors))
        return [(record, observed, staged, json.loads(payload) if isinstance(payload, str) else payload)
                for record, observed, staged, payload in cursor.fetchall()]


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
            SELECT run.outcome, run.error_class, run.finished_at, integration.cadence_seconds, integration.target_scope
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
    if row is None:
        return empty
    outcome, error_class, finished_at, cadence, scope = row
    return {
        "outcome": outcome, "error_class": error_class, "finished_at": finished_at,
        "cadence_seconds": int(cadence or 0), "bindings": _named_bindings(scope),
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
                  AND fact.state = 'settled'
                  AND (%s::text IS NULL OR endpoint.dataset = %s)
            )
        """, (integration, dataset, dataset))
        return bool(cursor.fetchone()[0])


def moab_fact_domains(integration, dataset, grants):
    """Domains of settled rows for this dataset that this viewer's grants can read.

    Used when the integration's usual domain returns nothing, so a stored domain the view maps
    differently can still be read. Domains the viewer cannot read are not returned.
    """
    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return []
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT DISTINCT public.fact_domain_key(endpoint.rbac_domain), endpoint.org_node_id
            FROM public.facts_endpoint AS endpoint
            WHERE endpoint.integration_key = %s AND endpoint.dataset = %s
              AND EXISTS (
                  SELECT 1 FROM public.facts_fact AS fact
                  WHERE fact.endpoint_id = endpoint.id
                    AND fact.state = 'settled' AND fact.payload IS NOT NULL
              )
        """, (integration, dataset))
        stored = cursor.fetchall()
    domains = []
    seen = set()
    for domain, node in stored:
        try:
            node_id = node if isinstance(node, UUID) else UUID(str(node))
        except (TypeError, ValueError):
            continue
        if (domain, "read", node_id) not in grants or domain in seen:
            continue
        seen.add(domain)
        domains.append(domain)
    return domains

