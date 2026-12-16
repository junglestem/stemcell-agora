from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("locations", "0003_client_sites"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(Path(__file__).with_suffix(".sql").read_text())]
