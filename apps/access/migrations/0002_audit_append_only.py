from django.db import migrations

SQL = """
CREATE TRIGGER access_auditentry_append_only BEFORE UPDATE OR DELETE ON access_auditentry FOR EACH ROW EXECUTE FUNCTION agora_forbid_change();
CREATE TRIGGER access_auditentry_no_truncate BEFORE TRUNCATE ON access_auditentry FOR EACH STATEMENT EXECUTE FUNCTION agora_forbid_change();
"""
REVERSE = "DROP TRIGGER access_auditentry_no_truncate ON access_auditentry; DROP TRIGGER access_auditentry_append_only ON access_auditentry;"


class Migration(migrations.Migration):
    dependencies = [("access", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
