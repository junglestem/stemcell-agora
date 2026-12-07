from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("s0_idp", "0001_initial")]
    operations = [
        migrations.RunSQL("CREATE SEQUENCE s0_sync_seq", "DROP SEQUENCE s0_sync_seq"),
    ]
