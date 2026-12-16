from django.db import migrations, models


class Migration(migrations.Migration):
    """Record tenant_id on the unmanaged target. The column is added by commondata."""

    dependencies = [
        ("canopy_registry", "0001_initial"),
        ("commondata", "0004_notification_target_tenant"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="notificationtarget",
                    name="tenant_id",
                    field=models.UUIDField(),
                ),
            ],
            database_operations=[],
        ),
    ]
