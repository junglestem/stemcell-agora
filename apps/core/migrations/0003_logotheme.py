from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_guard_functions"),
        ("tenancy", "0005_tenantsettingversion"),
    ]

    operations = [
        migrations.CreateModel(
            name="LogoTheme",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("primary", models.CharField(max_length=7)),
                ("light", models.JSONField()),
                ("dark", models.JSONField()),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("tenant", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="logo_theme", to="tenancy.tenant")),
            ],
        ),
    ]
