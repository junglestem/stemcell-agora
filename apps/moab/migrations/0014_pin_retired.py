from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("moab", "0013_pinned_view_share")]

    operations = [
        migrations.AddField(
            model_name="pin",
            name="retired",
            field=models.BooleanField(default=False),
        ),
    ]
