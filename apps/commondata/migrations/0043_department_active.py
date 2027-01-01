from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0042_freeze_composer_models")]
    operations = [
        migrations.RunSQL(
            "ALTER TABLE public.tenant_department ADD COLUMN is_active boolean NOT NULL DEFAULT true",
            "ALTER TABLE public.tenant_department DROP COLUMN is_active",
        ),
    ]
