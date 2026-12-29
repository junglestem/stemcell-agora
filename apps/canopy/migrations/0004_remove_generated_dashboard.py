from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("canopy_registry", "0003_parity_fields")]
    operations = [migrations.DeleteModel(name="GeneratedDashboard")]
