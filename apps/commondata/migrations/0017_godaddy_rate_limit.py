from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0016_partial_retries")]
    operations = [
        migrations.RunSQL(
            "ALTER TABLE public.collector_state ADD COLUMN rate_limit jsonb;",
            "ALTER TABLE public.collector_state DROP COLUMN rate_limit;",
        ),
    ]
