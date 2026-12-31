"""Capture admission evidence and the collector's declaration conformance state."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0040_capture_retention")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_run
                ADD COLUMN dataset_gate jsonb,
                ADD COLUMN conformance_measured boolean NOT NULL DEFAULT false;
            CREATE INDEX collector_run_gate_pending ON public.collector_run (finished_at)
                WHERE dataset_gate IS NOT NULL AND NOT conformance_measured;
            CREATE INDEX collector_run_gate_recent ON public.collector_run (integration_key, finished_at)
                WHERE dataset_gate IS NOT NULL;
            CREATE TABLE public.collector_conformance_flag (
                integration_key text NOT NULL,
                dataset text NOT NULL,
                defect text NOT NULL,
                classification text NOT NULL CHECK (classification IN ('decision', 'correction')),
                measurement jsonb NOT NULL,
                measured_at timestamptz NOT NULL,
                opened_at timestamptz NOT NULL,
                closed_at timestamptz,
                issue_number integer,
                issue_pending boolean NOT NULL DEFAULT true,
                PRIMARY KEY (integration_key, dataset, defect)
            );
            CREATE TABLE public.collector_conformance_pass (
                singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                measured_at timestamptz NOT NULL,
                declaration_version text NOT NULL
            );
            """,
            """
            DROP TABLE public.collector_conformance_pass;
            DROP TABLE public.collector_conformance_flag;
            DROP INDEX public.collector_run_gate_recent;
            DROP INDEX public.collector_run_gate_pending;
            ALTER TABLE public.collector_run DROP COLUMN dataset_gate, DROP COLUMN conformance_measured;
            """,
        ),
    ]
