from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0049_backoff_watch")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_conformance_pass
                ADD COLUMN offering_history jsonb NOT NULL DEFAULT '{}',
                ADD COLUMN offering_measured_at timestamptz;
            ALTER TABLE public.collector_conformance_flag
                DROP CONSTRAINT collector_conformance_flag_classification_check,
                ADD CHECK (classification IN ('decision', 'correction', 'widening', 'broken-api'));
            UPDATE public.collector_conformance_flag
            SET closed_at = now(), measured_at = now(), issue_pending = true,
                measurement = measurement || '{"superseded_by": "daily offering evidence (#924)"}'
            WHERE closed_at IS NULL AND (
                defect = 'clock' OR defect LIKE 'shape-path:%'
                OR (defect LIKE 'projection-path:%' AND NOT measurement ? 'inventory_sha256')
            );
            DO $$
            BEGIN
                IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'agora_app') THEN
                    GRANT SELECT ON public.collector_conformance_flag TO agora_app;
                END IF;
            END $$;
            """,
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'agora_app') THEN
                    REVOKE SELECT ON public.collector_conformance_flag FROM agora_app;
                END IF;
            END $$;
            DELETE FROM public.collector_conformance_flag WHERE classification IN ('widening', 'broken-api');
            ALTER TABLE public.collector_conformance_flag
                DROP CONSTRAINT collector_conformance_flag_classification_check,
                ADD CHECK (classification IN ('decision', 'correction'));
            ALTER TABLE public.collector_conformance_pass
                DROP COLUMN offering_history, DROP COLUMN offering_measured_at;
            """,
        ),
    ]
