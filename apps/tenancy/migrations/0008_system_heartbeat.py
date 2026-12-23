from django.db import migrations

from apps.tenancy.setting_seeds import SYSTEM_HEARTBEAT, SYSTEM_HEARTBEAT_V1


def seed_heartbeat(apps, schema_editor):
    """One beat for each tenant that does not have one yet. Newest revision wins."""
    alias = schema_editor.connection.alias
    Tenant = apps.get_model("tenancy", "Tenant")
    Version = apps.get_model("tenancy", "TenantSettingVersion")
    for tenant_id in Tenant.objects.using(alias).values_list("pk", flat=True).iterator():
        if Version.objects.using(alias).filter(tenant_id=tenant_id, key=SYSTEM_HEARTBEAT).exists():
            continue
        Version.objects.using(alias).create(
            tenant_id=tenant_id, key=SYSTEM_HEARTBEAT, version=1, text=SYSTEM_HEARTBEAT_V1,
        )


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0007_tenant_theme")]
    operations = [migrations.RunPython(seed_heartbeat, migrations.RunPython.noop)]
