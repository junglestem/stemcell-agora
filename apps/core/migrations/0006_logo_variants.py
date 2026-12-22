from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0005_logo_plate")]

    operations = [
        migrations.AlterField(
            model_name="tenantlogo", name="content", field=models.BinaryField(default=bytes),
        ),
        migrations.AddField(
            model_name="tenantlogo", name="dark_content", field=models.BinaryField(blank=True, default=bytes),
        ),
    ]
