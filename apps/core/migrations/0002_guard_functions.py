from django.db import migrations

# Shared trigger functions. Each owning app attaches them to its tables in its own guards migration. The rules live in the database
# so no code path (a script, a shell, a future view) can break them: users, tenants, nodes, memberships and locations are never
# deleted, and the audit and break-glass logs are append-only.
FORGET_NOTHING = """
CREATE FUNCTION agora_forbid_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'rows in % are deactivated, retired or archived, never deleted', TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
END $$;

CREATE FUNCTION agora_forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
END $$;
"""

DROP = "DROP FUNCTION agora_forbid_delete(); DROP FUNCTION agora_forbid_change();"


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [migrations.RunSQL(FORGET_NOTHING, DROP)]
