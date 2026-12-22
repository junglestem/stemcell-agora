from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0017_godaddy_rate_limit")]
    operations = [
        migrations.RunSQL(
            "ALTER TABLE public.collector_state ADD COLUMN waiting_for_reset boolean NOT NULL DEFAULT false;",
            "ALTER TABLE public.collector_state DROP COLUMN waiting_for_reset;",
        ),
    ]
