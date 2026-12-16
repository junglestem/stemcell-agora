"""Tenant-owner configuration for integrations staged during Phase A."""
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
