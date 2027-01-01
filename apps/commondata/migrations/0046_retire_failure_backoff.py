from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0045_remove_integration_time_zone")]

    operations = [
        migrations.RunSQL(
            "ALTER TABLE public.collector_integration DROP COLUMN failure_backoff",
            "ALTER TABLE public.collector_integration ADD COLUMN failure_backoff boolean NOT NULL DEFAULT true",
        ),
    ]
