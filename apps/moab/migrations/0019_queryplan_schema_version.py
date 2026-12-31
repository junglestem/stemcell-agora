from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("moab", "0018_template_label"),
    ]

    operations = [
        # Existing plans have no known compile-time schema and expire on their next ask.
        migrations.AddField(
            model_name="queryplan",
            name="schema_version",
            field=models.CharField(max_length=64, blank=True, default=""),
        ),
    ]
