from django.db import migrations


# Skipped beats are counted once, when the boundary closes, and kept on the
# state row. Full writes and stored Dittos are recounted from facts on refresh.
# The display Ditto counter stays the capture engine's own number.
FORWARD = """
ALTER TABLE public.collector_state
    ADD COLUMN skipped_full_writes bigint NOT NULL DEFAULT 0,
    ADD COLUMN compression_accounted timestamptz,
    ADD CONSTRAINT collector_state_skipped_full_writes_check
        CHECK (skipped_full_writes >= 0);

ALTER TABLE public.collector_capture_stat
    ADD COLUMN full_writes bigint NOT NULL DEFAULT 0,
    ADD COLUMN stored_dittos bigint NOT NULL DEFAULT 0,
    ADD CONSTRAINT collector_capture_stat_full_writes_check CHECK (full_writes >= 0),
    ADD CONSTRAINT collector_capture_stat_stored_dittos_check CHECK (stored_dittos >= 0);
"""

REVERSE = """
ALTER TABLE public.collector_capture_stat
    DROP CONSTRAINT collector_capture_stat_stored_dittos_check,
    DROP CONSTRAINT collector_capture_stat_full_writes_check,
    DROP COLUMN stored_dittos,
    DROP COLUMN full_writes;

ALTER TABLE public.collector_state
    DROP CONSTRAINT collector_state_skipped_full_writes_check,
    DROP COLUMN compression_accounted,
    DROP COLUMN skipped_full_writes;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0024_collector_cadence_anchor")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
