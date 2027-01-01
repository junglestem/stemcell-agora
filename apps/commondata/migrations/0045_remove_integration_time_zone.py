from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0044_settlement_spool")]

    operations = [
        migrations.RunSQL(
            """
            UPDATE public.collector_integration
            SET settings = settings - 'QBO_TIME_ZONE'
            WHERE integration_key IN ('quickbooks', 'quickbooks_demo')
              AND settings ? 'QBO_TIME_ZONE';
            """,
            migrations.RunSQL.noop,
        ),
    ]
