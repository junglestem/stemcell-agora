"""Move capture bookkeeping off the owner configuration row."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0046_retire_failure_backoff")]

    operations = [
        migrations.RunSQL(
            """
            DROP TRIGGER invalidate_collector_credential_capture ON public.collector_credential;
            DROP TRIGGER invalidate_collector_capture_binding ON public.collector_integration;
            DROP FUNCTION public.invalidate_collector_credential_capture();
            DROP FUNCTION public.invalidate_collector_capture();

            CREATE TABLE public.collector_capture_state (
                integration_key text PRIMARY KEY REFERENCES public.collector_integration ON DELETE CASCADE,
                capture_generation bigint NOT NULL DEFAULT 0,
                capture_evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
                capture_credential_digest text
            );

            INSERT INTO public.collector_capture_state
                (integration_key, capture_generation, capture_evidence, capture_credential_digest)
            SELECT integration_key, capture_generation, capture_evidence, capture_credential_digest
            FROM public.collector_integration;

            ALTER TABLE public.collector_integration
                DROP COLUMN capture_generation, DROP COLUMN capture_evidence, DROP COLUMN capture_credential_digest;

            CREATE FUNCTION public.seed_collector_capture_state() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            BEGIN
                INSERT INTO public.collector_capture_state (integration_key) VALUES (NEW.integration_key);
                RETURN NULL;
            END;
            $$;
            REVOKE EXECUTE ON FUNCTION public.seed_collector_capture_state() FROM PUBLIC;
            CREATE TRIGGER seed_collector_capture_state
            AFTER INSERT ON public.collector_integration
            FOR EACH ROW EXECUTE FUNCTION public.seed_collector_capture_state();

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
                WHERE c.endpoint_id = e.id AND e.integration_key = OLD.integration_key;

                UPDATE public.facts_endpoint SET latest_settled_fact_id = NULL
                WHERE integration_key = OLD.integration_key AND latest_settled_fact_id IS NOT NULL;
                RETURN NEW;
            END;
            $$;
            REVOKE EXECUTE ON FUNCTION public.invalidate_collector_capture() FROM PUBLIC;

            CREATE TRIGGER invalidate_collector_capture_generation
            BEFORE UPDATE ON public.collector_capture_state FOR EACH ROW
            WHEN (OLD.capture_generation IS DISTINCT FROM NEW.capture_generation
                  OR (OLD.capture_credential_digest IS NOT NULL
                      AND OLD.capture_credential_digest IS DISTINCT FROM NEW.capture_credential_digest))
            EXECUTE FUNCTION public.invalidate_collector_capture();

            CREATE FUNCTION public.invalidate_collector_capture_binding() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            BEGIN
                IF OLD.credential_env IS DISTINCT FROM NEW.credential_env
                   OR OLD.settings->'QBO_REALM_ID' IS DISTINCT FROM NEW.settings->'QBO_REALM_ID'
                   OR OLD.settings->'QBO_ENVIRONMENT' IS DISTINCT FROM NEW.settings->'QBO_ENVIRONMENT' THEN
                    UPDATE public.collector_capture_state
                    SET capture_generation = capture_generation + 1
                    WHERE integration_key = OLD.integration_key;
                ELSE
                    -- Serialize changes to the configuration snapshot checked by
                    -- Capture.finish() without resetting the credential binding.
                    PERFORM 1 FROM public.collector_capture_state
                    WHERE integration_key = OLD.integration_key FOR NO KEY UPDATE;
                END IF;
                RETURN NULL;
            END;
            $$;
            REVOKE EXECUTE ON FUNCTION public.invalidate_collector_capture_binding() FROM PUBLIC;
            CREATE TRIGGER invalidate_collector_capture_binding
            AFTER UPDATE ON public.collector_integration FOR EACH ROW
            WHEN (OLD.credential_env IS DISTINCT FROM NEW.credential_env
                  OR OLD.settings IS DISTINCT FROM NEW.settings
                  OR OLD.org_node_id IS DISTINCT FROM NEW.org_node_id
                  OR OLD.rbac_domain IS DISTINCT FROM NEW.rbac_domain
                  OR OLD.target_scope IS DISTINCT FROM NEW.target_scope)
            EXECUTE FUNCTION public.invalidate_collector_capture_binding();
            CREATE FUNCTION public.invalidate_collector_credential_capture() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            BEGIN
                IF TG_OP = 'UPDATE' AND OLD.ciphertext IS NOT DISTINCT FROM NEW.ciphertext THEN
                    RETURN NULL;
                END IF;
                -- Adding credentials before the first collector poll establishes a
                -- binding. Keep pre-staged facts available to the initial tune.
                UPDATE public.collector_capture_state i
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
            DROP TRIGGER invalidate_collector_capture_binding ON public.collector_integration;
            DROP FUNCTION public.invalidate_collector_credential_capture();
            DROP TRIGGER invalidate_collector_capture_generation ON public.collector_capture_state;
            DROP FUNCTION public.invalidate_collector_capture();

            DROP FUNCTION public.invalidate_collector_capture_binding();
            DROP TRIGGER seed_collector_capture_state ON public.collector_integration;
            DROP FUNCTION public.seed_collector_capture_state();

            ALTER TABLE public.collector_integration
                ADD COLUMN capture_generation bigint NOT NULL DEFAULT 0,
                ADD COLUMN capture_evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
                ADD COLUMN capture_credential_digest text;

            UPDATE public.collector_integration i
            SET capture_generation = c.capture_generation, capture_evidence = c.capture_evidence,
                capture_credential_digest = c.capture_credential_digest
            FROM public.collector_capture_state c WHERE c.integration_key = i.integration_key;

            DROP TABLE public.collector_capture_state;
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
        ),
    ]
