from django.db import migrations

# Immutability lives in the database so no code path (a script, a shell, a later view) can break it (the same stance as the tenancy and
# audit guards). Engines execution spec §3: a published definition is immutable; `formulation_pin` is written once at start and never
# updated; the history of a run is never deleted (it is the batch record's substrate).
SQL = """
-- A published definition's content never changes; its status may only move published -> superseded. Drafts are free to edit or delete.
CREATE FUNCTION workflow_definition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN
      RAISE EXCEPTION 'a published process definition is never deleted' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN OLD;
  END IF;
  IF OLD.status <> 'draft' THEN
    IF NEW.key IS DISTINCT FROM OLD.key OR NEW.version IS DISTINCT FROM OLD.version OR NEW.process_id IS DISTINCT FROM OLD.process_id
       OR NEW.bpmn_xml IS DISTINCT FROM OLD.bpmn_xml OR NEW.content_hash IS DISTINCT FROM OLD.content_hash
       OR NEW.form_specs IS DISTINCT FROM OLD.form_specs OR NEW.publisher_id IS DISTINCT FROM OLD.publisher_id
       OR NEW.published_at IS DISTINCT FROM OLD.published_at OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
      RAISE EXCEPTION 'a published process definition is immutable' USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status <> OLD.status AND NOT (OLD.status = 'published' AND NEW.status = 'superseded') THEN
      RAISE EXCEPTION 'a published process definition may only move to superseded' USING ERRCODE = 'restrict_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER workflow_definition_guard BEFORE UPDATE OR DELETE ON workflow_processdefinition FOR EACH ROW EXECUTE FUNCTION workflow_definition_guard();

-- The stored hash is the sha256 of the stored text, so it can always be re-verified from the row (E0 finding 1: text, not jsonb).
ALTER TABLE workflow_processdefinition ADD CONSTRAINT workflow_definition_hash_matches_text
  CHECK (content_hash = encode(sha256(convert_to(bpmn_xml, 'UTF8')), 'hex'));

-- An instance never changes the definition it was pinned to, its business key, its site or its formulation pin. (`pins` is not
-- listed: the audited re-pin action of E5 changes it.)
CREATE FUNCTION workflow_instance_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.definition_id IS DISTINCT FROM OLD.definition_id
     OR NEW.business_key IS DISTINCT FROM OLD.business_key OR NEW.org_node_id IS DISTINCT FROM OLD.org_node_id
     OR NEW.formulation_pin IS DISTINCT FROM OLD.formulation_pin OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'a process instance never changes its definition, business key, site or formulation pin' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER workflow_instance_guard BEFORE UPDATE ON workflow_processinstance FOR EACH ROW EXECUTE FUNCTION workflow_instance_guard();

CREATE TRIGGER workflow_instance_no_delete BEFORE DELETE ON workflow_processinstance FOR EACH ROW EXECUTE FUNCTION agora_forbid_delete();
CREATE TRIGGER workflow_receipt_append_only BEFORE UPDATE OR DELETE ON workflow_advancereceipt FOR EACH ROW EXECUTE FUNCTION agora_forbid_change();
"""
REVERSE = """
DROP TRIGGER workflow_receipt_append_only ON workflow_advancereceipt;
DROP TRIGGER workflow_instance_no_delete ON workflow_processinstance;
DROP TRIGGER workflow_instance_guard ON workflow_processinstance; DROP FUNCTION workflow_instance_guard();
ALTER TABLE workflow_processdefinition DROP CONSTRAINT workflow_definition_hash_matches_text;
DROP TRIGGER workflow_definition_guard ON workflow_processdefinition; DROP FUNCTION workflow_definition_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("workflow", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
