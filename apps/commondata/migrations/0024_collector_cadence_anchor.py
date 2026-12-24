from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0023_composer_model")]

    # The cadence anchor is the past instant used to compute a cadence-derived
    # due. Explicit marks have no anchor. The old flags survive as display data.
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_state ADD COLUMN cadence_anchor timestamptz;
            ALTER TABLE public.collector_state RENAME COLUMN waiting_for_reset TO paced_continuation;

            UPDATE public.collector_state AS s
            SET cadence_anchor = COALESCE(
                (SELECT max(r.started_at) FROM public.collector_run AS r
                 WHERE r.integration_key = s.integration_key),
                s.due_at
            )
            WHERE s.due_at IS NOT NULL AND s.throttle_streak = 0 AND NOT s.paced_continuation;

            UPDATE public.collector_state
            SET partial_retries = 0
            WHERE throttle_streak > 0 OR paced_continuation;
            """,
            """
            ALTER TABLE public.collector_state RENAME COLUMN paced_continuation TO waiting_for_reset;
            ALTER TABLE public.collector_state DROP COLUMN cadence_anchor;
            """,
        ),
    ]
