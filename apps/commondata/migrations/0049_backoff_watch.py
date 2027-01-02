"""Durable incident evidence for the collector's backoff watch."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0048_quickbooks_source_request")]
    operations = [
        migrations.RunSQL(
            """
            CREATE TABLE public.collector_backoff_incident (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                integration_key text NOT NULL UNIQUE REFERENCES public.collector_integration
                    ON DELETE CASCADE,
                observed_at timestamptz NOT NULL,
                previous_success_run bigint NOT NULL,
                last_success_at timestamptz,
                failure_count integer NOT NULL,
                error_class text,
                backoff_until timestamptz,
                issue_number integer
            );
            CREATE INDEX collector_run_success
                ON public.collector_run (integration_key, id)
                WHERE outcome = 'settled';
            """,
            """
            DROP INDEX public.collector_run_success;
            DROP TABLE public.collector_backoff_incident;
            """,
        ),
    ]
