from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0003_collector_config")]
    operations = [
        migrations.RunSQL("""
            ALTER TABLE collector_integration DROP CONSTRAINT collector_integration_rbac_domain_check,
                ADD CONSTRAINT collector_integration_rbac_domain_check
                CHECK (rbac_domain IN ('operational', 'financial', 'people', 'customer_service', 'sales_marketing'));
            ALTER TABLE facts_endpoint DROP CONSTRAINT facts_endpoint_rbac_domain_check,
                ADD CONSTRAINT facts_endpoint_rbac_domain_check
                CHECK (rbac_domain IN ('operational', 'financial', 'people', 'customer_service', 'sales_marketing'));

            CREATE FUNCTION fact_domain_key(domain text)
            RETURNS text LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
                SELECT CASE domain
                    WHEN 'operational' THEN 'operations'
                    WHEN 'financial' THEN 'finance'
                    WHEN 'people' THEN 'human_resources'
                    ELSE domain
                END
            $$;

            CREATE OR REPLACE FUNCTION facts_scope_allows(domain text, node_id uuid, published boolean)
            RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
                SELECT COALESCE(
                    (NULLIF(current_setting('app.fact_grants', true), '')::jsonb -> public.fact_domain_key(domain) -> 'read')
                        @> jsonb_build_array(node_id::text)
                    AND (current_setting('app.public_only', true) = 'false'
                         OR (current_setting('app.public_only', true) = 'true'
                             AND published AND domain = 'operational')),
                    false
                )
            $$;

            CREATE OR REPLACE VIEW v_shared_facts WITH (security_barrier = true) AS
            SELECT f.id, e.id AS endpoint_id, e.integration_key, e.dataset, e.org_node_id,
                   public.fact_domain_key(e.rbac_domain) AS rbac_domain,
                   e.public, e.category, f.source_record, f.observed_at, f.staged_at, f.payload,
                   f.id = e.latest_settled_fact_id AS is_current
            FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
            WHERE f.state = 'settled'
              AND facts_scope_allows(e.rbac_domain, e.org_node_id, e.public);

            CREATE OR REPLACE VIEW v_operational_facts WITH (security_barrier = true) AS
            SELECT * FROM v_shared_facts WHERE rbac_domain = 'operations';
        """),
    ]
