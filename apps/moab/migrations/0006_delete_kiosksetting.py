from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("moab", "0005_chess"),
    ]

    operations = [
        migrations.DeleteModel(name="KioskSetting"),
    ]
