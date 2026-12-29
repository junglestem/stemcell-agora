"""Rename the collector integration key prism to grafana and clear the staging cut.

The key is the primary key and child foreign keys are not ON UPDATE CASCADE, so the
row is copied and non-secret children are retargeted. The old row is disabled
to preserve the secret-store foreign key. The token is handled by the deploy
command. A project allow-list and leftover Influx settings are removed.

Shell tables are updated only when they already exist. This migration can run
before the moab app creates them.
"""
from django.db import migrations

SQL = """
DO $rename$
DECLARE
    cols text;
    child record;
BEGIN
    IF EXISTS (SELECT 1 FROM public.collector_integration WHERE integration_key = 'prism')
       AND NOT EXISTS (SELECT 1 FROM public.collector_integration WHERE integration_key = 'grafana') THEN
        SELECT string_agg(quote_ident(column_name), ', ' ORDER BY ordinal_position)
          INTO cols
          FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = 'collector_integration'
           AND column_name <> 'integration_key';
        EXECUTE format(
            'INSERT INTO public.collector_integration (integration_key, %s) '
            'SELECT %L, %s FROM public.collector_integration WHERE integration_key = %L',
            cols, 'grafana', cols, 'prism');
    END IF;

    IF EXISTS (SELECT 1 FROM public.collector_integration WHERE integration_key = 'grafana')
       AND EXISTS (SELECT 1 FROM public.collector_integration WHERE integration_key = 'prism') THEN
        FOR child IN
            SELECT n.nspname AS schema_name, c.relname AS table_name, a.attname AS column_name
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY (con.conkey)
            WHERE con.contype = 'f' AND con.confrelid = 'public.collector_integration'::regclass
              AND n.nspname <> 'collector_secret'
        LOOP
            EXECUTE format(
                'UPDATE %I.%I SET %I = %L WHERE %I = %L',
                child.schema_name, child.table_name, child.column_name, 'grafana',
                child.column_name, 'prism');
        END LOOP;

        IF to_regclass('moab_local.shell_pin') IS NOT NULL THEN
            UPDATE moab_local.shell_pin
            SET sources = (
                SELECT COALESCE(jsonb_agg(
                    CASE WHEN item = 'prism' THEN 'grafana' ELSE item END ORDER BY ord
                ), '[]'::jsonb)
                FROM jsonb_array_elements_text(COALESCE(sources, '[]'::jsonb))
                    WITH ORDINALITY AS element(item, ord)
            )
            WHERE sources @> '["prism"]'::jsonb;
            UPDATE moab_local.shell_pin
            SET spec = jsonb_set(spec, '{integration}', '"grafana"'::jsonb, false)
            WHERE spec->>'integration' = 'prism';
            UPDATE moab_local.shell_pin
            SET spec = jsonb_set(spec, '{integrations}', (
                SELECT COALESCE(jsonb_agg(
                    CASE WHEN item = 'prism' THEN 'grafana' ELSE item END ORDER BY ord
                ), '[]'::jsonb)
                FROM jsonb_array_elements_text(spec->'integrations')
                    WITH ORDINALITY AS element(item, ord)
            ), false)
            WHERE jsonb_typeof(spec->'integrations') = 'array'
              AND spec->'integrations' @> '["prism"]'::jsonb;
        END IF;

        IF to_regclass('moab_local.shell_selectedcontext') IS NOT NULL THEN
            UPDATE moab_local.shell_selectedcontext
            SET sources = (
                SELECT COALESCE(jsonb_agg(
                    CASE WHEN item = 'prism' THEN 'grafana' ELSE item END ORDER BY ord
                ), '[]'::jsonb)
                FROM jsonb_array_elements_text(COALESCE(sources, '[]'::jsonb))
                    WITH ORDINALITY AS element(item, ord)
            )
            WHERE sources @> '["prism"]'::jsonb;
        END IF;

        IF to_regclass('moab_local.shell_queryhistory') IS NOT NULL THEN
            DELETE FROM moab_local.shell_queryhistory AS history
            WHERE history.source = 'prism'
              AND EXISTS (
                  SELECT 1 FROM moab_local.shell_queryhistory AS kept
                  WHERE kept.owner_sub = history.owner_sub AND kept.source = 'grafana'
              );
            UPDATE moab_local.shell_queryhistory SET source = 'grafana' WHERE source = 'prism';
        END IF;

        UPDATE public.collector_integration
        SET credential_env = ARRAY(
                SELECT name FROM unnest(COALESCE(credential_env, '{}')) AS name
                WHERE name NOT LIKE 'INFLUX_%'
            ),
            settings = (
                SELECT COALESCE(jsonb_object_agg(key, value), '{}'::jsonb)
                FROM jsonb_each(COALESCE(settings, '{}'::jsonb)) AS item(key, value)
                WHERE key NOT LIKE 'INFLUX_%'
            ),
            target_scope = COALESCE(target_scope, '{}'::jsonb) - 'project'
        WHERE integration_key = 'grafana';

        -- Deleting the parent would make PostgreSQL access the secret schema
        -- for its foreign-key check, even on stacks without a legacy token.
        UPDATE public.collector_integration SET enabled = false
        WHERE integration_key = 'prism' AND enabled;
    END IF;
END
$rename$;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0036_request_budget")]
    operations = [migrations.RunSQL(SQL, migrations.RunSQL.noop)]
