from django.db import migrations

# Append-only with one exception, the retention rule: an entry may be deleted only once it is older than 12 months, never updated,
# and the table is never truncated. So a bug or a bypass cannot rewrite or shorten the business-process audit trail.
SQL = """
CREATE FUNCTION logs_logentry_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.at < now() - interval '12 months' THEN
      RETURN OLD;
    END IF;
  END IF;
  RAISE EXCEPTION 'log entries are append-only; only entries older than 12 months may be trimmed' USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER logs_logentry_guard BEFORE UPDATE OR DELETE ON logs_logentry FOR EACH ROW EXECUTE FUNCTION logs_logentry_guard();
CREATE TRIGGER logs_logentry_no_truncate BEFORE TRUNCATE ON logs_logentry FOR EACH STATEMENT EXECUTE FUNCTION agora_forbid_change();
"""
REVERSE = """
DROP TRIGGER logs_logentry_no_truncate ON logs_logentry; DROP TRIGGER logs_logentry_guard ON logs_logentry; DROP FUNCTION logs_logentry_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("logs", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
