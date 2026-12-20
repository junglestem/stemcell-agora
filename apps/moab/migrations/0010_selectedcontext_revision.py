from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('moab', '0009_selectedcontext'),
    ]

    operations = [
        migrations.AddField(
            model_name='selectedcontext',
            name='revision',
            field=models.BigIntegerField(default=0),
        ),
    ]
