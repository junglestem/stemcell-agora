from django.db import migrations


LEGACY_SHARED_FACTS_VIEW = """
            CREATE OR REPLACE VIEW v_shared_facts WITH (security_barrier = true) AS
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
              AND (current_setting('app.public_only', true) = 'false'
                   OR (current_setting('app.public_only', true) = 'true'
                       AND e.public AND e.rbac_domain = 'operational'));

"""
SHARED_FACTS_VIEW = LEGACY_SHARED_FACTS_VIEW.replace(
    "e.rbac_domain = 'operational'", "public.fact_domain_key(e.rbac_domain) = 'operations'",
)


class Migration(migrations.Migration):
    dependencies = [
        ("commondata", "0004_fact_grants"),
        ("commondata", "0004_notification_target_tenant"),
    ]
    operations = [
        migrations.RunSQL("""
            ALTER TABLE collector_integration
                ADD COLUMN demo_owner_sub text,
                DROP CONSTRAINT collector_integration_rbac_domain_check,
                DROP CONSTRAINT collector_integration_check,
                ADD CONSTRAINT collector_integration_rbac_domain_check CHECK (rbac_domain IN ('operations', 'finance', 'human_resources',
                    'customer_service', 'sales_marketing', 'operational', 'financial', 'people')),
                ADD CONSTRAINT collector_integration_check CHECK (rbac_domain IN ('operations', 'operational') OR NOT public);
            ALTER TABLE facts_endpoint
                DROP CONSTRAINT facts_endpoint_rbac_domain_check,
                DROP CONSTRAINT facts_endpoint_check,
                ADD CONSTRAINT facts_endpoint_rbac_domain_check CHECK (rbac_domain IN ('operations', 'finance', 'human_resources',
                    'customer_service', 'sales_marketing', 'operational', 'financial', 'people')),
                ADD CONSTRAINT facts_endpoint_check CHECK (rbac_domain IN ('operations', 'operational') OR NOT public);
        """, """
            ALTER TABLE collector_integration DROP COLUMN demo_owner_sub;
            UPDATE collector_integration SET rbac_domain = CASE rbac_domain
                WHEN 'operations' THEN 'operational' WHEN 'finance' THEN 'financial'
                WHEN 'human_resources' THEN 'people' ELSE rbac_domain END;
            UPDATE facts_endpoint SET rbac_domain = CASE rbac_domain
                WHEN 'operations' THEN 'operational' WHEN 'finance' THEN 'financial'
                WHEN 'human_resources' THEN 'people' ELSE rbac_domain END;
            ALTER TABLE collector_integration
                DROP CONSTRAINT collector_integration_rbac_domain_check,
                DROP CONSTRAINT collector_integration_check,
                ADD CONSTRAINT collector_integration_rbac_domain_check
                    CHECK (rbac_domain IN ('operational', 'financial', 'people', 'customer_service', 'sales_marketing')),
                ADD CONSTRAINT collector_integration_check CHECK (rbac_domain = 'operational' OR NOT public);
            ALTER TABLE facts_endpoint
                DROP CONSTRAINT facts_endpoint_rbac_domain_check,
                DROP CONSTRAINT facts_endpoint_check,
                ADD CONSTRAINT facts_endpoint_rbac_domain_check
                    CHECK (rbac_domain IN ('operational', 'financial', 'people', 'customer_service', 'sales_marketing')),
                ADD CONSTRAINT facts_endpoint_check CHECK (rbac_domain = 'operational' OR NOT public);
        """),
        migrations.RunSQL(SHARED_FACTS_VIEW, LEGACY_SHARED_FACTS_VIEW),
    ]
