from django.db import migrations


# Full writes, stored Dittos, and skip credits share one per-endpoint window:
# the facts retention kept on that endpoint. A credit is the records that
# endpoint held when the boundary closed. The counter added in 0025 is still
# zero here, because that column ships in this same unreleased series, so there
# is no integration-wide lump to split across endpoints.
# The snapshot stores the windowed skip count beside the fact counts so a
# refresh cannot mix a lifetime total with a pruned history.
FORWARD = """
CREATE TABLE public.collector_compression_credit (
    integration_key text NOT NULL
        REFERENCES public.collector_integration (integration_key) ON DELETE CASCADE,
    endpoint_id bigint NOT NULL
        REFERENCES public.facts_endpoint (id) ON DELETE CASCADE,
    effective_at timestamptz NOT NULL,
    credits bigint NOT NULL,
    PRIMARY KEY (endpoint_id, effective_at),
    CONSTRAINT collector_compression_credit_check CHECK (credits >= 0)
);
CREATE INDEX collector_compression_credit_integration
    ON public.collector_compression_credit (integration_key, effective_at);

ALTER TABLE public.collector_capture_stat
    ADD COLUMN skipped_full_writes bigint NOT NULL DEFAULT 0,
    ADD CONSTRAINT collector_capture_stat_skipped_full_writes_check
        CHECK (skipped_full_writes >= 0);

UPDATE public.collector_capture_stat AS stat
SET skipped_full_writes = state.skipped_full_writes
FROM public.collector_state AS state
WHERE state.integration_key = stat.integration_key
  AND state.skipped_full_writes > 0;
"""

REVERSE = """
ALTER TABLE public.collector_capture_stat
    DROP CONSTRAINT collector_capture_stat_skipped_full_writes_check,
    DROP COLUMN skipped_full_writes;

DROP TABLE public.collector_compression_credit;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0027_schedule_revision_history")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
