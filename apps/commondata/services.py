"""Tenant-owner configuration for integrations staged during Phase A."""
from collections.abc import Mapping
import json
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections
from psycopg.types.json import Jsonb

from apps.access import services as access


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


def resolve_grants(claims):
    """Resolve verified D6 claims to immutable (domain, verb, UUID) tuples."""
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
    return frozenset(units)


def bind_fact_grants(cursor, grants, *, public_only=False):
    """Bind resolved grants on the shared-view connection inside its request transaction."""
    claims = {}
    for domain, verb, node_id in sorted(grants):
        claims.setdefault(domain, {}).setdefault(verb, []).append(str(node_id))
    cursor.execute(
        "SELECT set_config('app.fact_grants', %s, true), set_config('app.public_only', %s, true)",
        (json.dumps(claims), "true" if public_only else "false"),
    )
