from django.db import migrations

from apps.core.logo_color import LogoImageError, NoUsableColor, derive_supplied_logo, plate_choice


def derive_saved_palettes(apps, schema_editor):
    alias = schema_editor.connection.alias
    themes = apps.get_model("core", "LogoTheme").objects.using(alias)
    logos = apps.get_model("core", "TenantLogo").objects.using(alias)
    for theme in themes.iterator():
        row = logos.filter(tenant_id=theme.tenant_id).values_list("content", "dark_content").first()
        light = bytes(row[0] or b"") if row else b""
        dark = bytes(row[1] or b"") if row else b""
        try:
            derived = derive_supplied_logo(light, dark, plate_choice(theme.light))
        except (LogoImageError, NoUsableColor):
            # The uploaded artwork can remain even when it cannot supply a palette.
            theme.delete(using=alias)
            continue
        theme.primary = derived["primary_hex"]
        theme.light = derived["light"]
        theme.dark = derived["dark"]
        theme.save(using=alias, update_fields=["primary", "light", "dark"])


class Migration(migrations.Migration):
    dependencies = [("core", "0006_logo_variants")]
    operations = [migrations.RunPython(derive_saved_palettes, migrations.RunPython.noop)]
