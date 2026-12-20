from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("moab", "0010_selectedcontext_revision"),
    ]

    operations = [
        migrations.CreateModel(
            name="SelectedPolicyVersion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("owner_sub", models.CharField(max_length=64)),
                ("version", models.PositiveIntegerField()),
            ],
            options={
                "db_table": '"moab_local"."shell_selectedpolicyversion"',
                "constraints": [
                    models.UniqueConstraint(fields=("owner_sub",), name="one_selected_policy_version_per_user"),
                ],
            },
        ),
    ]
