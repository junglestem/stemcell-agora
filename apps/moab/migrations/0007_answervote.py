from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("moab", "0006_delete_kiosksetting"),
    ]

    operations = [
        migrations.CreateModel(
            name="AnswerVote",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("owner_sub", models.CharField(max_length=64)),
                ("answer_key", models.CharField(max_length=64)),
                ("vote", models.CharField(max_length=4)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": '"moab_local"."shell_answervote"',
                "constraints": [
                    models.UniqueConstraint(fields=("owner_sub", "answer_key"), name="one_vote_per_user_per_answer"),
                ],
            },
        ),
    ]
