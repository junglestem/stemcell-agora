from django.db import migrations

# How many early partial-coverage polls this episode has already scheduled.
# Existing rows start at 0. A 429 streak is throttle_streak, not this count.

class Migration(migrations.Migration):
    dependencies = [("commondata", "0015_collector_credential_presence")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_state
                ADD COLUMN partial_retries integer NOT NULL DEFAULT 0
                    CHECK (partial_retries >= 0);
            """,
            "ALTER TABLE public.collector_state DROP COLUMN partial_retries;",
        ),
    ]
