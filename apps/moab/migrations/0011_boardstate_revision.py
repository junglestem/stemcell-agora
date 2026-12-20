from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('moab', '0010_selectedcontext_revision'),
    ]

    operations = [
        migrations.AddField(
            model_name='savedboardstate',
            name='revision',
            field=models.BigIntegerField(default=0),
        ),
    ]
