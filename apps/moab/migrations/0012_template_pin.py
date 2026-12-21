from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("moab", "0011_selectedpolicyversion"),
    ]

    operations = [
        migrations.AddField(
            model_name="pin",
            name="template_key",
            field=models.CharField(blank=True, db_index=True, default="", help_text="Stable id of a dashboard template across versions; empty on a personal pin", max_length=64),
        ),
        migrations.AddField(
            model_name="pin",
            name="version",
            field=models.PositiveIntegerField(default=0, help_text="Template revision, counting up from 1 the way a policy version does; 0 on a personal pin"),
        ),
        migrations.AddField(
            model_name="pin",
            name="binding",
            field=models.CharField(blank=True, default="", help_text="exact: the saved queries stay bound; open: the dataset is chosen when the template is loaded", max_length=8),
        ),
        migrations.AddField(
            model_name="pin",
            name="audience",
            field=models.JSONField(blank=True, default=list, help_text="Org node ids that may load this template. Empty on a personal pin"),
        ),
        migrations.AlterField(
            model_name="pin",
            name="kind",
            field=models.CharField(choices=[("view", "view"), ("board", "board"), ("integration", "integration"), ("template", "template")], default="view", max_length=12),
        ),
        migrations.AddConstraint(
            model_name="pin",
            constraint=models.UniqueConstraint(condition=models.Q(("template_key", ""), _negated=True), fields=("template_key", "version"), name="one_template_version"),
        ),
    ]
