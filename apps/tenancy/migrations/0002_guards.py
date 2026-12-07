from django.db import migrations

SQL = """
CREATE TRIGGER tenancy_tenant_no_delete BEFORE DELETE ON tenancy_tenant FOR EACH ROW EXECUTE FUNCTION agora_forbid_delete();
CREATE TRIGGER tenancy_orgnode_no_delete BEFORE DELETE ON tenancy_orgnode FOR EACH ROW EXECUTE FUNCTION agora_forbid_delete();

-- The hard tenant boundary at the data layer: a node's parent must be its own tenant's corporate root (two levels in v1), and a node
-- never changes tenant. The schema allows any depth; relaxing the depth rule later is a change to this function, not a migration of data.
CREATE FUNCTION tenancy_orgnode_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p record;
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.tenant_id <> OLD.tenant_id THEN
    RAISE EXCEPTION 'an org node never changes tenant' USING ERRCODE = 'restrict_violation';
  END IF;
  IF NEW.parent_id IS NOT NULL THEN
    SELECT tenant_id, kind, parent_id INTO p FROM tenancy_orgnode WHERE id = NEW.parent_id;
    IF p.tenant_id <> NEW.tenant_id THEN
      RAISE EXCEPTION 'a node''s parent must belong to the same tenant' USING ERRCODE = 'restrict_violation';
    END IF;
    IF p.kind <> 'corporate' OR p.parent_id IS NOT NULL THEN
      RAISE EXCEPTION 'the org tree is two levels in v1: a site''s parent is the corporate root' USING ERRCODE = 'restrict_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tenancy_orgnode_guard BEFORE INSERT OR UPDATE ON tenancy_orgnode FOR EACH ROW EXECUTE FUNCTION tenancy_orgnode_guard();
"""
REVERSE = """
DROP TRIGGER tenancy_orgnode_guard ON tenancy_orgnode; DROP FUNCTION tenancy_orgnode_guard();
DROP TRIGGER tenancy_orgnode_no_delete ON tenancy_orgnode; DROP TRIGGER tenancy_tenant_no_delete ON tenancy_tenant;
"""


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
