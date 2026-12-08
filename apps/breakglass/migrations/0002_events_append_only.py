from django.db import migrations

SQL = """
CREATE TRIGGER breakglass_event_append_only BEFORE UPDATE OR DELETE ON breakglass_breakglassevent FOR EACH ROW EXECUTE FUNCTION agora_forbid_change();
CREATE TRIGGER breakglass_event_no_truncate BEFORE TRUNCATE ON breakglass_breakglassevent FOR EACH STATEMENT EXECUTE FUNCTION agora_forbid_change();
"""
REVERSE = "DROP TRIGGER breakglass_event_no_truncate ON breakglass_breakglassevent; DROP TRIGGER breakglass_event_append_only ON breakglass_breakglassevent;"


class Migration(migrations.Migration):
    dependencies = [("breakglass", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
