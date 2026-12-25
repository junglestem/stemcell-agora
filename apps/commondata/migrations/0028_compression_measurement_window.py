from django.db import migrations


# Skip credits, full writes, and stored Dittos share one measurement window:
# the facts still retained. Each credited boundary is stamped when it took
# effect. Retention deletes a credit once it is older than those facts.
# The snapshot stores the windowed skip count beside the fact counts so a
# refresh cannot mix a lifetime total with a pruned history.
FORWARD = """
CREATE TABLE public.collector_compression_credit (
    integration_key text NOT NULL
        REFERENCES public.collector_integration (integration_key) ON DELETE CASCADE,
    effective_at timestamptz NOT NULL,
    credits bigint NOT NULL,
    PRIMARY KEY (integration_key, effective_at),
    CONSTRAINT collector_compression_credit_check CHECK (credits >= 0)
);

INSERT INTO public.collector_compression_credit (integration_key, effective_at, credits)
SELECT integration_key, coalesce(compression_accounted, now()), skipped_full_writes
FROM public.collector_state
WHERE skipped_full_writes > 0;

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
