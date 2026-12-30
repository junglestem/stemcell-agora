"""Invalidate capture state when the collector's source binding changes."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0038_plaid_items")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_integration
                ADD COLUMN capture_generation bigint NOT NULL DEFAULT 0,
                ADD COLUMN capture_credential_digest text;

            CREATE FUNCTION public.invalidate_collector_capture() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            BEGIN
                NEW.capture_evidence := '{}'::jsonb;
                IF NEW.capture_credential_digest IS NOT DISTINCT FROM OLD.capture_credential_digest THEN
                    NEW.capture_credential_digest := NULL;
                END IF;
                NEW.capture_generation := OLD.capture_generation + 1;
                UPDATE public.collector_state
                SET cursor = NULL, last_success_at = NULL
                WHERE integration_key = OLD.integration_key;

                DELETE FROM public.facts_record_current c
                USING public.facts_endpoint e
                WHERE c.endpoint_id = e.id AND e.integration_key = OLD.integration_key
                  AND (TG_ARGV[0] <> 'company' OR e.dataset <> 'exchangerate');

                UPDATE public.facts_endpoint SET latest_settled_fact_id = NULL
                WHERE integration_key = OLD.integration_key
                  AND (TG_ARGV[0] <> 'company' OR dataset <> 'exchangerate')
                  AND latest_settled_fact_id IS NOT NULL;
                RETURN NEW;
            END;
            $$;
            REVOKE EXECUTE ON FUNCTION public.invalidate_collector_capture() FROM PUBLIC;

            -- Repair the already-flipped production binding. Rates are shared reference
            -- data, so keep their current rows while restarting the company sweep.
            CREATE TRIGGER invalidate_production_qbo_capture
            BEFORE UPDATE ON public.collector_integration FOR EACH ROW
            EXECUTE FUNCTION public.invalidate_collector_capture('company');

            UPDATE public.collector_integration SET capture_evidence = '{}'::jsonb
            WHERE integration_key = 'quickbooks' AND settings->>'QBO_ENVIRONMENT' = 'production';
            DROP TRIGGER invalidate_production_qbo_capture ON public.collector_integration;

            CREATE TRIGGER invalidate_collector_capture_binding
            BEFORE UPDATE ON public.collector_integration FOR EACH ROW
            WHEN (OLD.credential_env IS DISTINCT FROM NEW.credential_env
                  OR OLD.settings->'QBO_REALM_ID' IS DISTINCT FROM NEW.settings->'QBO_REALM_ID'
                  OR OLD.settings->'QBO_ENVIRONMENT' IS DISTINCT FROM NEW.settings->'QBO_ENVIRONMENT'
                  OR OLD.capture_generation IS DISTINCT FROM NEW.capture_generation
                  OR (OLD.capture_credential_digest IS NOT NULL
                      AND OLD.capture_credential_digest IS DISTINCT FROM NEW.capture_credential_digest))
            EXECUTE FUNCTION public.invalidate_collector_capture('all');

            CREATE FUNCTION public.invalidate_collector_credential_capture() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            BEGIN
                IF TG_OP = 'UPDATE' AND OLD.ciphertext IS NOT DISTINCT FROM NEW.ciphertext THEN
                    RETURN NULL;
                END IF;
                -- Adding credentials before the first collector poll establishes a
                -- binding. Keep pre-staged facts available to the initial tune.
                UPDATE public.collector_integration i
                SET capture_generation = i.capture_generation + 1
                WHERE i.integration_key = COALESCE(NEW.integration_key, OLD.integration_key)
                  AND (TG_OP <> 'INSERT' OR i.capture_credential_digest IS NOT NULL
                       OR EXISTS (
                           SELECT FROM public.collector_state s
                           WHERE s.integration_key = i.integration_key
                             AND (s.cursor IS NOT NULL OR s.last_success_at IS NOT NULL)
                       ));
                RETURN NULL;
            END;
            $$;
            REVOKE EXECUTE ON FUNCTION public.invalidate_collector_credential_capture() FROM PUBLIC;

            CREATE TRIGGER invalidate_collector_credential_capture
            AFTER INSERT OR UPDATE OF ciphertext OR DELETE ON public.collector_credential
            FOR EACH ROW EXECUTE FUNCTION public.invalidate_collector_credential_capture();

            """,
            """
            DROP TRIGGER invalidate_collector_credential_capture ON public.collector_credential;
            DROP FUNCTION public.invalidate_collector_credential_capture();
            DROP TRIGGER invalidate_collector_capture_binding ON public.collector_integration;
            DROP FUNCTION public.invalidate_collector_capture();
            ALTER TABLE public.collector_integration DROP COLUMN capture_generation, DROP COLUMN capture_credential_digest;
            """,
        ),
    ]
