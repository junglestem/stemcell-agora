from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("outbox", "0002_outboxmessage_html_body")]

    operations = [
        migrations.AddField(
            model_name="outboxmessage",
            name="qr_url",
            field=models.TextField(blank=True, default=""),
        ),
    ]
