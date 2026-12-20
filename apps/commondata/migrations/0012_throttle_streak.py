from django.db import migrations

# consecutive_failures on a deployed row counts cadence retries from before this
# policy. Those must not set the first throttle wait. throttle_streak starts at 0
# on every existing row and counts only deferrals this policy records.

class Migration(migrations.Migration):
    dependencies = [("commondata", "0011_settled_run_staging")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_state
                ADD COLUMN throttle_streak integer NOT NULL DEFAULT 0
                    CHECK (throttle_streak >= 0);
            """,
            "ALTER TABLE public.collector_state DROP COLUMN throttle_streak;",
        ),
    ]
