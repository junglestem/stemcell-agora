from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("locations", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(
        "CREATE TRIGGER locations_location_no_delete BEFORE DELETE ON locations_location FOR EACH ROW EXECUTE FUNCTION agora_forbid_delete();",
        "DROP TRIGGER locations_location_no_delete ON locations_location;",
    )]
