from django.db import migrations

from apps.core.logo_color import LogoImageError, PLATES, analyze_plate


def backfill_plate(apps, schema_editor):
    theme_model = apps.get_model("core", "LogoTheme")
    logo_model = apps.get_model("core", "TenantLogo")
    alias = schema_editor.connection.alias
    for logo in logo_model.objects.using(alias).iterator():
        theme = theme_model.objects.using(alias).filter(tenant_id=logo.tenant_id).first()
        if not theme or "logo-plate" in theme.light:
            continue
        try:
            plate = PLATES[analyze_plate(bytes(logo.content))["recommended"]]
        except LogoImageError:
            continue
        theme.light["logo-plate"] = plate
        theme.dark["logo-plate"] = plate
        theme.save(using=alias, update_fields=["light", "dark"])


class Migration(migrations.Migration):
    dependencies = [("core", "0004_tenantlogo")]
    operations = [migrations.RunPython(backfill_plate, migrations.RunPython.noop)]
