from django.db import migrations

# A published decision definition is immutable, and the rule lives in the database so no code path can step around it (the engine SDK
# enforces nothing: E0 finding 6). The shape follows the append-only audit tables (agora_forbid_change) with the state machine this
# table needs:
#   draft       may change freely (its bytes and hash), may be deleted, may become published; never superseded directly, and its key
#               and version never change.
#   published   may change in exactly one way: to superseded, with `updated_at` the only other column allowed to differ.
#   superseded  never changes.
#   published and superseded rows are never deleted; the table is never truncated.
# The CHECK constraint ties the hash to the stored bytes: content_hash is SHA-256 of the UTF-8 text, so a hash that does not match
# what is stored (the failure a jsonb column would cause) cannot be written.
SQL = """
ALTER TABLE rules_decisiondefinition ADD CONSTRAINT rules_decision_hash_matches_bytes
  CHECK (content_hash = encode(sha256(convert_to(jdm, 'UTF8')), 'hex'));

CREATE FUNCTION rules_decisiondefinition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status = 'draft' THEN
      RETURN OLD;
    END IF;
    RAISE EXCEPTION 'a published decision definition is never deleted (%@%)', OLD.key, OLD.version USING ERRCODE = 'restrict_violation';
  END IF;
  IF OLD.status = 'draft' THEN
    IF NEW.status = 'superseded' THEN
      RAISE EXCEPTION 'a draft is published before it can be superseded (%@%)', OLD.key, OLD.version USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.key <> OLD.key OR NEW.version <> OLD.version THEN
      RAISE EXCEPTION 'a draft''s key and version never change (%@%)', OLD.key, OLD.version USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'published' AND NEW.status = 'superseded'
     AND ROW(NEW.id, NEW.key, NEW.version, NEW.jdm, NEW.content_hash, NEW.publisher_id, NEW.created_at, NEW.published_at)
         IS NOT DISTINCT FROM ROW(OLD.id, OLD.key, OLD.version, OLD.jdm, OLD.content_hash, OLD.publisher_id, OLD.created_at, OLD.published_at) THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'a published decision definition is immutable (%@%); publish a new version instead', OLD.key, OLD.version USING ERRCODE = 'restrict_violation';
END $$;

CREATE TRIGGER rules_decisiondefinition_guard BEFORE UPDATE OR DELETE ON rules_decisiondefinition FOR EACH ROW EXECUTE FUNCTION rules_decisiondefinition_guard();
CREATE TRIGGER rules_decisiondefinition_no_truncate BEFORE TRUNCATE ON rules_decisiondefinition FOR EACH STATEMENT EXECUTE FUNCTION agora_forbid_change();
"""
REVERSE = """
DROP TRIGGER rules_decisiondefinition_no_truncate ON rules_decisiondefinition;
DROP TRIGGER rules_decisiondefinition_guard ON rules_decisiondefinition;
DROP FUNCTION rules_decisiondefinition_guard();
ALTER TABLE rules_decisiondefinition DROP CONSTRAINT rules_decision_hash_matches_bytes;
"""


class Migration(migrations.Migration):
    dependencies = [("rules", "0001_initial"), ("core", "0002_guard_functions")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
