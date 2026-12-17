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


def bind_fact_grants(cursor, claims, *, public_only=False):
    """Bind verified D6 anchors inside the shared-view connection's request transaction."""
    bound = {}
    for domain, verb, node_id in sorted(_grant_anchors(claims)):
        bound.setdefault(domain, {}).setdefault(verb, []).append(str(node_id))
    cursor.execute(
        "SELECT set_config('app.fact_grants', %s, true), set_config('app.public_only', %s, true)",
        (json.dumps(bound), "true" if public_only else "false"),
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


def moab_integration_keys(grants, *, demo_owner_sub=None):
    """Read only catalog metadata, filtered by D6 units or the demo catalog's owner."""
    tenant = tenancy.deployment_tenant()
    if not tenant or not tenant.is_active:
        return frozenset()
    nodes = {node for node, _, owner in tenancy.active_graph() if owner == tenant.pk}
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            SELECT integration_key, org_node_id, public.fact_domain_key(rbac_domain), demo_owner_sub
            FROM public.collector_integration WHERE org_node_id = ANY(%s::uuid[])
        """, (list(nodes),))
        return frozenset(
            key for key, node, domain, demo in cursor.fetchall()
            if (demo == demo_owner_sub if demo_owner_sub else (domain, "read", node) in grants)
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
