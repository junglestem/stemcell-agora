from django.db import migrations

# The prior-count baseline compared a frozen snapshot to live history. A failed
# poll can append history without a new settled run, and retention can append
# and prune so the history count does not move. The settled run stores how many
# data observations it inserted. The snapshot copies that number and does not
# recompute it. Dispatch still does not read capture_mode.

FORWARD = """
ALTER TABLE public.collector_run
    ADD COLUMN staged_observations bigint,
    ADD CONSTRAINT collector_run_staged_observations_check
        CHECK (staged_observations >= 0);

ALTER TABLE public.collector_capture_stat
    ADD COLUMN staged_observations bigint,
    ADD CONSTRAINT collector_capture_stat_staged_observations_check
        CHECK (staged_observations >= 0);

ALTER TABLE public.collector_capture_stat
    DROP CONSTRAINT collector_capture_stat_prior_history_check,
    DROP CONSTRAINT collector_capture_stat_prior_records_check,
    DROP CONSTRAINT collector_capture_stat_prior_captures_check,
    DROP COLUMN prior_history_rows,
    DROP COLUMN prior_records,
    DROP COLUMN prior_captures;
"""

REVERSE = """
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

ALTER TABLE public.collector_capture_stat
    DROP CONSTRAINT collector_capture_stat_staged_observations_check,
    DROP COLUMN staged_observations;

ALTER TABLE public.collector_run
    DROP CONSTRAINT collector_run_staged_observations_check,
    DROP COLUMN staged_observations;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0010_capture_staging")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
