from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0003_collector_config")]
    operations = [
        migrations.RunSQL("""
            CREATE OR REPLACE FUNCTION facts_scope_allows(domain text, node_id uuid, published boolean)
            RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
                SELECT COALESCE(
                    (NULLIF(current_setting('app.fact_grants', true), '')::jsonb -> domain -> 'read')
                        @> jsonb_build_array(node_id::text)
                    AND (current_setting('app.public_only', true) = 'false'
                         OR (current_setting('app.public_only', true) = 'true'
                             AND published AND domain = 'operational')),
                    false
                )
            $$;

            CREATE OR REPLACE VIEW v_shared_facts WITH (security_barrier = true) AS
            SELECT f.id, e.id AS endpoint_id, e.integration_key, e.dataset, e.org_node_id, e.rbac_domain,
                   e.public, e.category, f.source_record, f.observed_at, f.staged_at, f.payload,
                   f.id = e.latest_settled_fact_id AS is_current
            FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
            WHERE f.state = 'settled'
              AND facts_scope_allows(e.rbac_domain, e.org_node_id, e.public);
        """),
    ]
