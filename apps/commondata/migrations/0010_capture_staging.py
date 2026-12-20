from django.db import migrations

# The previous snapshot of captures, records, and history. The next refresh
# compares them so an enabled integration whose settled cycles stage nothing
# is visible. Dispatch still does not read capture_mode.

FORWARD = """
ALTER TABLE public.collector_capture_stat
    ADD COLUMN prior_captures bigint,
    ADD COLUMN prior_records bigint,
    ADD COLUMN prior_history_rows bigint,
    ADD CONSTRAINT collector_capture_stat_prior_captures_check
        CHECK (prior_captures >= 0),
    ADD CONSTRAINT collector_capture_stat_prior_records_check
        CHECK (prior_records >= 0),
    ADD CONSTRAINT collector_capture_stat_prior_history_check
        CHECK (prior_history_rows >= 0);
"""

REVERSE = """
ALTER TABLE public.collector_capture_stat
    DROP CONSTRAINT collector_capture_stat_prior_history_check,
    DROP CONSTRAINT collector_capture_stat_prior_records_check,
    DROP CONSTRAINT collector_capture_stat_prior_captures_check,
    DROP COLUMN prior_history_rows,
    DROP COLUMN prior_records,
    DROP COLUMN prior_captures;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0009_capture_mode")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
