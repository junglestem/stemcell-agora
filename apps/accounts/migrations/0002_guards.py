from django.db import migrations

SQL = """
CREATE TRIGGER accounts_user_no_delete BEFORE DELETE ON accounts_user FOR EACH ROW EXECUTE FUNCTION agora_forbid_delete();
CREATE TRIGGER accounts_membership_no_delete BEFORE DELETE ON accounts_membership FOR EACH ROW EXECUTE FUNCTION agora_forbid_delete();
"""
REVERSE = "DROP TRIGGER accounts_membership_no_delete ON accounts_membership; DROP TRIGGER accounts_user_no_delete ON accounts_user;"


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
