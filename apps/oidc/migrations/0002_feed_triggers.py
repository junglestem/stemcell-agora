import uuid

from django.db import migrations

# The identity change feed is fed by the DATABASE, not by application code. Every write to a user, membership, grant, tenant or org
# node, from any code path (the services, a shell, a script), records a change here, so the feed cannot silently miss one (S0 finding:
# "a write that bypasses the services layer is invisible to the feed").
#
# Ordering: agora_feed_touch takes a transaction-scoped advisory lock BEFORE it inserts, and the lock is held until commit. Positions
# (the identity sequence on oidc_feedchange.seq) are therefore assigned in commit order, so a client whose cursor is at N can never
# miss a change that commits later with a lower position (the classic outbox gap). Identity writes are rare, so serializing them is cheap.
SQL = """
CREATE FUNCTION agora_feed_touch(kind text, entity uuid) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(5304404);
  INSERT INTO oidc_feedchange(kind, entity_id) VALUES (kind, entity);
END $$;

-- users: identity-bearing columns only (last_login changes on every sign-in and is not feed data)
CREATE FUNCTION agora_feed_user() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND OLD.email IS NOT DISTINCT FROM NEW.email AND OLD.name IS NOT DISTINCT FROM NEW.name
     AND OLD.is_active IS NOT DISTINCT FROM NEW.is_active AND OLD.password IS NOT DISTINCT FROM NEW.password THEN
    RETURN NULL;
  END IF;
  PERFORM agora_feed_touch('user', NEW.id);
  RETURN NULL;
END $$;
CREATE TRIGGER agora_feed_user AFTER INSERT OR UPDATE ON accounts_user FOR EACH ROW EXECUTE FUNCTION agora_feed_user();

-- memberships change which tenants (and so which grants) count for a user
CREATE FUNCTION agora_feed_membership() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND OLD.is_active IS NOT DISTINCT FROM NEW.is_active THEN RETURN NULL; END IF;
  PERFORM agora_feed_touch('user', NEW.user_id);
  RETURN NULL;
END $$;
CREATE TRIGGER agora_feed_membership AFTER INSERT OR UPDATE ON accounts_membership FOR EACH ROW EXECUTE FUNCTION agora_feed_membership();

-- grants: the holder's effective grants change (both holders if a row is re-pointed)
CREATE FUNCTION agora_feed_grant() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('INSERT', 'UPDATE') THEN PERFORM agora_feed_touch('user', NEW.user_id); END IF;
  IF TG_OP IN ('UPDATE', 'DELETE') AND (TG_OP = 'DELETE' OR OLD.user_id <> NEW.user_id) THEN PERFORM agora_feed_touch('user', OLD.user_id); END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER agora_feed_grant AFTER INSERT OR UPDATE OR DELETE ON access_grant FOR EACH ROW EXECUTE FUNCTION agora_feed_grant();

-- tenants: the tenant row, and (when it is retired or restored) every member's effective grants
CREATE FUNCTION agora_feed_tenant() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE u uuid;
BEGIN
  PERFORM agora_feed_touch('tenant', NEW.id);
  IF TG_OP = 'UPDATE' AND OLD.is_active IS DISTINCT FROM NEW.is_active THEN
    FOR u IN SELECT DISTINCT user_id FROM accounts_membership WHERE tenant_id = NEW.id LOOP PERFORM agora_feed_touch('user', u); END LOOP;
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER agora_feed_tenant AFTER INSERT OR UPDATE ON tenancy_tenant FOR EACH ROW EXECUTE FUNCTION agora_feed_tenant();

-- org nodes: the node row, and (when the shape or state of the tree changes) every holder of a grant anywhere in that tenant,
-- because a new or retired site changes the expansion of every grant above it
CREATE FUNCTION agora_feed_node() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE u uuid;
BEGIN
  PERFORM agora_feed_touch('node', NEW.id);
  IF TG_OP = 'INSERT' OR OLD.is_active IS DISTINCT FROM NEW.is_active OR OLD.parent_id IS DISTINCT FROM NEW.parent_id THEN
    FOR u IN SELECT DISTINCT g.user_id FROM access_grant g JOIN tenancy_orgnode n ON n.id = g.node_id WHERE n.tenant_id = NEW.tenant_id LOOP
      PERFORM agora_feed_touch('user', u);
    END LOOP;
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER agora_feed_node AFTER INSERT OR UPDATE ON tenancy_orgnode FOR EACH ROW EXECUTE FUNCTION agora_feed_node();

-- the log itself is append-only
CREATE TRIGGER oidc_feedchange_append_only BEFORE UPDATE OR DELETE ON oidc_feedchange FOR EACH ROW EXECUTE FUNCTION agora_forbid_change();
"""

REVERSE = """
DROP TRIGGER oidc_feedchange_append_only ON oidc_feedchange;
DROP TRIGGER agora_feed_node ON tenancy_orgnode; DROP FUNCTION agora_feed_node();
DROP TRIGGER agora_feed_tenant ON tenancy_tenant; DROP FUNCTION agora_feed_tenant();
DROP TRIGGER agora_feed_grant ON access_grant; DROP FUNCTION agora_feed_grant();
DROP TRIGGER agora_feed_membership ON accounts_membership; DROP FUNCTION agora_feed_membership();
DROP TRIGGER agora_feed_user ON accounts_user; DROP FUNCTION agora_feed_user();
DROP FUNCTION agora_feed_touch(text, uuid);
"""


def create_epoch(apps, schema_editor):
    apps.get_model("oidc", "FeedState").objects.get_or_create(pk=1, defaults={"epoch": uuid.uuid4()})


class Migration(migrations.Migration):
    dependencies = [
        ("oidc", "0001_initial"),
        ("accounts", "0002_guards"),
        ("access", "0002_audit_append_only"),
        ("tenancy", "0002_guards"),
        ("core", "0002_guard_functions"),
    ]
    operations = [migrations.RunSQL(SQL, REVERSE), migrations.RunPython(create_epoch, migrations.RunPython.noop)]
