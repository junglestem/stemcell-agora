from django.db import migrations


# Grants decide every row. There is no public-scope alternative.
# Expand/contract (docs/deploy.md, Deploy sequence): this release replaces the
# view only. collector_integration.demo_owner_sub stays, with the table's
# grants, because the previous web build still selects the column when opening
# the signed-in board. The column drop is a later release, after that build is
# retired. The reverse restores the view 0005 left in place (grant ancestry,
# then the public_only alternative). The closing parenthesis of EXISTS stays.
_VIEW_BODY = """
            WITH RECURSIVE ancestors AS (
                SELECT n.id AS node_id, n.id AS anchor_id, n.parent_id, n.tenant_id
                FROM tenancy_orgnode n JOIN tenancy_tenant t ON t.id = n.tenant_id
                WHERE n.is_active AND t.is_active
                UNION
                SELECT a.node_id, p.id, p.parent_id, p.tenant_id
                FROM tenancy_orgnode p
                JOIN ancestors a ON p.id = a.parent_id AND p.tenant_id = a.tenant_id
                WHERE p.is_active
            )
            SELECT f.id, e.id AS endpoint_id, e.integration_key, e.dataset, e.org_node_id,
                   public.fact_domain_key(e.rbac_domain) AS rbac_domain,
                   e.public, e.category, f.source_record, f.observed_at, f.staged_at, f.payload,
                   f.id = e.latest_settled_fact_id AS is_current
            FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
            WHERE f.state = 'settled'
              AND EXISTS (
                  SELECT FROM ancestors a
                  WHERE a.node_id = e.org_node_id
                    AND (NULLIF(current_setting('app.fact_grants', true), '')::jsonb
                         -> public.fact_domain_key(e.rbac_domain) -> 'read')
                        @> jsonb_build_array(a.anchor_id::text)
              )
"""

SHARED_FACTS_VIEW = (
    "CREATE OR REPLACE VIEW v_shared_facts WITH (security_barrier = true) AS"
    + _VIEW_BODY
    + ";\n"
)

PRIOR_SHARED_FACTS_VIEW = (
    "CREATE OR REPLACE VIEW v_shared_facts WITH (security_barrier = true) AS"
    + _VIEW_BODY
    + """
              AND (current_setting('app.public_only', true) = 'false'
                   OR (current_setting('app.public_only', true) = 'true'
                       AND e.public AND public.fact_domain_key(e.rbac_domain) = 'operations'));
"""
)


class Migration(migrations.Migration):
    dependencies = [("commondata", "0005_step6_domains")]
    operations = [
        migrations.RunSQL(SHARED_FACTS_VIEW, PRIOR_SHARED_FACTS_VIEW),
    ]
