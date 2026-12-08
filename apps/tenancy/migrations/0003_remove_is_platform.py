from django.db import migrations


class Migration(migrations.Migration):
    """Issue #21: the platform tenant is no longer a construct. access.0003 has already retired any existing one as data."""

    dependencies = [("tenancy", "0002_guards"), ("access", "0003_retire_platform_layer")]
    operations = [
        migrations.RemoveConstraint(model_name="tenant", name="tenancy_one_platform_tenant"),
        migrations.RemoveField(model_name="tenant", name="is_platform"),
    ]
