from django.db import migrations


class Migration(migrations.Migration):
    """A notification target is owned by one tenant.

    Phase A stored only the address. Binding and Grafana generation then
    resolved the target by primary key, so one tenant could attach another's
    address. The column is the ownership the route check and the bundle both use.
    """

    dependencies = [("commondata", "0003_collector_config")]

    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE registry_notification_target
                ADD COLUMN tenant_id uuid NOT NULL REFERENCES tenancy_tenant (id);
            """,
            "ALTER TABLE registry_notification_target DROP COLUMN tenant_id",
        ),
    ]
