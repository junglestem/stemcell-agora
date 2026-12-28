from importlib import import_module

from django.db import migrations

# Snapshot of the poller registry with Websites moved to the front.
ORDER = (
    "websites", "analytics", "cpanel", "github", "godaddy", "homeassistant",
    "nodered", "plaid", "porkbun", "prism", "proxmox", "quickbooks",
    "render", "square", "unifi_home",
)
HEARTBEAT_VIEW = import_module("apps.commondata.migrations.0022_system_heartbeat").VIEW
SCHEDULER_VIEW = HEARTBEAT_VIEW.replace("CREATE VIEW", "CREATE OR REPLACE VIEW").replace(
    "END AS beat_seconds",
    """END AS beat_seconds,
    (SELECT CASE
        WHEN threads.text ~ '^[0-9]{1,10}$'
        THEN CASE WHEN threads.text::bigint BETWEEN 1 AND 2147483647
                  THEN threads.text::integer END
     END
     FROM public.tenancy_tenantsettingversion AS threads
     WHERE threads.key = 'collector-max-threads' AND threads.tenant_id = version.tenant_id
     ORDER BY threads.version DESC LIMIT 1) AS max_threads""",
)


def seed_order(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_integration AS integration
            SET run_order = positions.position
            FROM unnest(%s::text[]) WITH ORDINALITY AS positions(key, position)
            WHERE integration.integration_key = positions.key
        """, (list(ORDER),))


class Migration(migrations.Migration):
    dependencies = [("commondata", "0030_manual_cadence")]
    operations = [
        migrations.RunSQL(
            "ALTER TABLE public.collector_integration ADD COLUMN run_order integer NOT NULL DEFAULT 2147483647 "
            "CHECK (run_order > 0)",
            "ALTER TABLE public.collector_integration DROP COLUMN run_order",
        ),
        migrations.RunPython(seed_order, migrations.RunPython.noop),
        # Keep the column on rollback so the existing view grants survive.
        migrations.RunSQL(SCHEDULER_VIEW, SCHEDULER_VIEW.replace(
            "threads.key = 'collector-max-threads'", "false",
        )),
    ]
