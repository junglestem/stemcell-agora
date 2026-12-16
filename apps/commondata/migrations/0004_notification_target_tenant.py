from django.db import migrations


# A target whose routes all sit in one tenant takes that tenant. A target whose
# routes span tenants, or a target with no route, has no owner. Those rows are
# removed so the address is not left readable, and the column can then be required.
_ADD_OWNER = """
    ALTER TABLE registry_notification_target
        ADD COLUMN tenant_id uuid REFERENCES tenancy_tenant (id)
"""
_ASSIGN_UNAMBIGUOUS = """
    UPDATE registry_notification_target AS target
    SET tenant_id = owned.tenant_id
    FROM (
        SELECT route.target_id,
               (array_agg(DISTINCT location.tenant_id))[1] AS tenant_id
        FROM registry_notification_route AS route
        JOIN registry_twin_threshold AS threshold ON threshold.id = route.threshold_id
        JOIN registry_twin AS twin ON twin.id = threshold.twin_id
        JOIN locations_location AS location ON location.id = twin.location_id
        GROUP BY route.target_id
        HAVING COUNT(DISTINCT location.tenant_id) = 1
    ) AS owned
    WHERE target.id = owned.target_id
"""
_DROP_UNOWNED_ROUTES = """
    DELETE FROM registry_notification_route AS route
    USING registry_notification_target AS target
    WHERE route.target_id = target.id
      AND target.tenant_id IS NULL
"""
_DROP_UNOWNED_TARGETS = """
    DELETE FROM registry_notification_target
    WHERE tenant_id IS NULL
"""
_REQUIRE_OWNER = """
    ALTER TABLE registry_notification_target
        ALTER COLUMN tenant_id SET NOT NULL
"""
_FORWARD = (
    _ADD_OWNER,
    _ASSIGN_UNAMBIGUOUS,
    _DROP_UNOWNED_ROUTES,
    _DROP_UNOWNED_TARGETS,
    _REQUIRE_OWNER,
)
_BACKWARD = "ALTER TABLE registry_notification_target DROP COLUMN tenant_id"


def _forwards(_apps, schema_editor):
    for statement in _FORWARD:
        schema_editor.execute(statement)


def _backwards(_apps, schema_editor):
    schema_editor.execute(_BACKWARD)


class Migration(migrations.Migration):
    """A notification target is owned by one tenant.

    Phase A stored only the address. Adding the owner as NOT NULL in one step
    is rejected once any target exists. The column is added empty, a target
    whose routes all belong to one tenant keeps those routes and takes that
    tenant, and a target that is shared or unattached is removed with its
    routes so the address is not exposed. The column is then required.
    """

    dependencies = [("commondata", "0003_collector_config")]

    operations = [
        migrations.RunPython(_forwards, _backwards),
    ]
