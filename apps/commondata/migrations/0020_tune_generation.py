from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0019_integration_model")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_integration
                ADD COLUMN tune_generation bigint NOT NULL DEFAULT 0,
                ADD COLUMN override_generation bigint NOT NULL DEFAULT 0,
                ADD COLUMN tune_clear_generation bigint NOT NULL DEFAULT 0;
            """,
            """
            ALTER TABLE public.collector_integration
                DROP COLUMN tune_generation,
                DROP COLUMN override_generation,
                DROP COLUMN tune_clear_generation;
            """,
        ),
    ]
