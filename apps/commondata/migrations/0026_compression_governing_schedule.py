from django.db import migrations


# The skip decision is taken from the schedule that governs a boundary while
# that boundary is still open. schedule_revised_at is when a later cadence or
# deadline write landed, so accounting can tell it from the governing schedule.
FORWARD = """
ALTER TABLE public.collector_state
    ADD COLUMN schedule_revised_at timestamptz,
    ADD COLUMN compression_boundary timestamptz,
    ADD COLUMN compression_mode text,
    ADD COLUMN compression_cadence integer,
    ADD COLUMN compression_due timestamptz,
    ADD COLUMN compression_mark timestamptz,
    ADD COLUMN compression_partials integer,
    ADD COLUMN compression_server_wait boolean;
"""

REVERSE = """
ALTER TABLE public.collector_state
    DROP COLUMN compression_server_wait,
    DROP COLUMN compression_partials,
    DROP COLUMN compression_mark,
    DROP COLUMN compression_due,
    DROP COLUMN compression_cadence,
    DROP COLUMN compression_mode,
    DROP COLUMN compression_boundary,
    DROP COLUMN schedule_revised_at;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0025_compression_counts")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
