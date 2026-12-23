from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("moab", "0014_pin_retired"),
    ]

    operations = [
        migrations.AddField(
            model_name="answervote",
            name="categories",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="answervote",
            name="explanation",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="answervote",
            name="history",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="answervote",
            name="interaction",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="answervote",
            name="binding",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="answervote",
            name="changed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="answervote",
            name="vote",
            field=models.CharField(blank=True, default="", max_length=4),
        ),
    ]
