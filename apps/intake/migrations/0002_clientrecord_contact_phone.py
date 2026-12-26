from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("intake", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientrecord",
            name="contact_phone",
            field=models.CharField(blank=True, max_length=40),
        ),
    ]
