from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0006_smart_board_revision_deletion")]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="theme",
            field=models.CharField(db_default="junglestem", default="junglestem", max_length=32),
        ),
    ]
