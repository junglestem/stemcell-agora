from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0014_department_fact_reads")]
    operations = [
        migrations.RunSQL(
            "ALTER TABLE public.collector_state ADD COLUMN resolved_credential_names text[];",
            "ALTER TABLE public.collector_state DROP COLUMN resolved_credential_names;",
        ),
    ]
