"""Per-integration request budget and failure backoff.

``request_budget`` is the maximum outbound calls in a rolling minute.
``failure_backoff`` turns on the stretched retry. ``backoff_until`` is the
wait already chosen, so a plain cadence due and a stretched wait stay distinct.
"""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0035_capture_snapshot_schedule")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_integration
                ADD COLUMN request_budget integer NOT NULL DEFAULT 60
                    CHECK (request_budget >= 1 AND request_budget <= 1000000),
                ADD COLUMN failure_backoff boolean NOT NULL DEFAULT true;
            ALTER TABLE public.collector_state
                ADD COLUMN backoff_until timestamptz;
            """,
            """
            ALTER TABLE public.collector_state DROP COLUMN backoff_until;
            ALTER TABLE public.collector_integration
                DROP COLUMN failure_backoff,
                DROP COLUMN request_budget;
            """,
        ),
    ]
