from django.db import migrations

# Ask reads need the latest settled observation of each source record. Scanning
# v_shared_facts history with DISTINCT ON times out at production Home Assistant
# volume (issue #193). facts_record_current holds that pointer; a trigger keeps it
# current on every settled insert. The view reuses the grant filter from migration 0006.

_GRANT_FILTER = """
              AND EXISTS (
                  SELECT FROM ancestors a
                  WHERE a.node_id = e.org_node_id
                    AND (NULLIF(current_setting('app.fact_grants', true), '')::jsonb
                         -> public.fact_domain_key(e.rbac_domain) -> 'read')
                        @> jsonb_build_array(a.anchor_id::text)
              )
"""

_ANCESTORS = """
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
"""

FORWARD = f"""
            CREATE TABLE facts_record_current (
                endpoint_id bigint NOT NULL REFERENCES facts_endpoint (id) ON DELETE CASCADE,
                source_record text NOT NULL,
                fact_id bigint NOT NULL,
                fact_state text GENERATED ALWAYS AS ('settled'::text) STORED,
                PRIMARY KEY (endpoint_id, source_record),
                FOREIGN KEY (endpoint_id, fact_id, fact_state)
                    REFERENCES facts_fact (endpoint_id, id, state)
                    ON DELETE CASCADE
            );

            CREATE INDEX facts_fact_latest_per_record
                ON facts_fact (endpoint_id, source_record, observed_at DESC, id DESC)
                WHERE state = 'settled';

            CREATE FUNCTION facts_point_current() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
            BEGIN
                IF NEW.state = 'settled' THEN
                    INSERT INTO facts_record_current AS cur (endpoint_id, source_record, fact_id)
                    VALUES (NEW.endpoint_id, NEW.source_record, NEW.id)
                    ON CONFLICT (endpoint_id, source_record) DO UPDATE
                    SET fact_id = EXCLUDED.fact_id
                    WHERE (SELECT ROW(f.observed_at, f.id)
                           FROM facts_fact f WHERE f.id = cur.fact_id)
                        < ROW(NEW.observed_at, NEW.id);
                END IF;
                RETURN NEW;
            END;
            $$;

            CREATE TRIGGER facts_fact_point_current
            AFTER INSERT ON facts_fact
            FOR EACH ROW EXECUTE FUNCTION facts_point_current();

            INSERT INTO facts_record_current (endpoint_id, source_record, fact_id)
            SELECT DISTINCT ON (endpoint_id, source_record) endpoint_id, source_record, id
            FROM facts_fact
            WHERE state = 'settled'
            ORDER BY endpoint_id, source_record, observed_at DESC, id DESC;

            CREATE OR REPLACE VIEW v_shared_current_facts WITH (security_barrier = true) AS
            {_ANCESTORS}
            SELECT f.id, e.id AS endpoint_id, e.integration_key, e.dataset, e.org_node_id,
                   public.fact_domain_key(e.rbac_domain) AS rbac_domain,
                   e.public, e.category, f.source_record, f.observed_at, f.staged_at, f.payload,
                   true AS is_current
            FROM facts_record_current c
            JOIN facts_fact f ON f.endpoint_id = c.endpoint_id AND f.id = c.fact_id AND f.state = 'settled'
            JOIN facts_endpoint e ON e.id = c.endpoint_id
            WHERE true
            {_GRANT_FILTER};

            CREATE OR REPLACE VIEW v_operational_current_facts WITH (security_barrier = true) AS
            SELECT * FROM v_shared_current_facts WHERE rbac_domain = 'operations';
"""

REVERSE = """
            DROP VIEW IF EXISTS v_operational_current_facts;
            DROP VIEW IF EXISTS v_shared_current_facts;
            DROP TRIGGER IF EXISTS facts_fact_point_current ON facts_fact;
            DROP FUNCTION IF EXISTS facts_point_current();
            DROP INDEX IF EXISTS facts_fact_latest_per_record;
            DROP TABLE IF EXISTS facts_record_current;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0007_github_target_scope")]
    operations = [
        migrations.RunSQL(FORWARD, REVERSE),
    ]
