from django.db import migrations

# cadence_mode is auto or manual. aligned_beat_seconds is the beat the stored
# auto cadence was expressed against, so a later beat change rebases the rung
# without rewriting the row. The view is the collector's read of the tenant
# setting. agora_collector has no grant on the settings table itself.

COLUMNS = """
ALTER TABLE public.collector_state
    ADD COLUMN consecutive_dittos integer NOT NULL DEFAULT 0,
    ADD COLUMN last_fire_mark timestamptz;

ALTER TABLE public.collector_integration
    ADD COLUMN cadence_mode text NOT NULL DEFAULT 'auto',
    ADD COLUMN aligned_beat_seconds integer NOT NULL DEFAULT 300,
    ADD CONSTRAINT collector_integration_cadence_mode_check
        CHECK (cadence_mode IN ('auto', 'manual')),
    ADD CONSTRAINT collector_integration_aligned_beat_check
        CHECK (aligned_beat_seconds > 0);
"""

DROP_COLUMNS = """
ALTER TABLE public.collector_state DROP COLUMN last_fire_mark, DROP COLUMN consecutive_dittos;
ALTER TABLE public.collector_integration
    DROP CONSTRAINT collector_integration_aligned_beat_check,
    DROP CONSTRAINT collector_integration_cadence_mode_check,
    DROP COLUMN aligned_beat_seconds,
    DROP COLUMN cadence_mode;
"""

# One deployment beat: the earliest tenant's newest system-heartbeat revision.
# Illegal text yields NULL and the scheduler uses the 300s default.
VIEW = """
CREATE VIEW public.v_system_heartbeat WITH (security_barrier = true) AS
SELECT CASE
    WHEN version.text ~ '^[0-9]+$'
     AND char_length(version.text) <= 5
     AND version.text::bigint BETWEEN 1 AND 3600
    THEN version.text::integer
END AS beat_seconds
FROM public.tenancy_tenantsettingversion AS version
WHERE version.key = 'system-heartbeat'
  AND version.tenant_id = (
      SELECT id FROM public.tenancy_tenant ORDER BY created_at, id LIMIT 1
  )
ORDER BY version.version DESC
LIMIT 1;
"""

DROP_VIEW = "DROP VIEW IF EXISTS public.v_system_heartbeat;"


def normalize_deadlines(apps, schema_editor):
    """Move deadlines the previous scheduler stored onto the beat. The view has to exist first."""
    from apps.commondata.collector.heartbeat import nearest_beat, read_beat, snap_up

    with schema_editor.connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute("""
            SELECT s.integration_key, s.due_at, s.throttle_streak > 0 OR s.waiting_for_reset,
                   s.partial_retries
            FROM public.collector_state s
            JOIN public.collector_integration i ON i.integration_key = s.integration_key
            WHERE i.cadence_mode = 'auto' AND s.due_at IS NOT NULL
        """)
        for key, due, waiting, retries in cursor.fetchall():
            if retries and not waiting:
                continue
            mark = snap_up(due, beat) if waiting else nearest_beat(due, beat)
            if mark != due:
                cursor.execute(
                    "UPDATE public.collector_state SET due_at = %s WHERE integration_key = %s",
                    (mark, key),
                )


def align_cadence(apps, schema_editor):
    """Ceil each stored cadence onto the default beat rails. The fleet at 300s stays at 300s."""
    from apps.commondata.collector.heartbeat import migrated_cadence

    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT integration_key, cadence_seconds FROM public.collector_integration")
        rows = cursor.fetchall()
        for key, seconds in rows:
            aligned, beat = migrated_cadence(seconds)
            cursor.execute(
                """
                UPDATE public.collector_integration
                SET cadence_seconds = %s, aligned_beat_seconds = %s
                WHERE integration_key = %s
                  AND (cadence_seconds <> %s OR aligned_beat_seconds <> %s)
                """,
                (aligned, beat, key, aligned, beat),
            )


class Migration(migrations.Migration):
    dependencies = [
        ("commondata", "0021_ditto_capture"),
        ("tenancy", "0008_system_heartbeat"),
    ]
    operations = [
        migrations.RunSQL(COLUMNS, DROP_COLUMNS),
        migrations.RunPython(align_cadence, migrations.RunPython.noop),
        migrations.RunSQL(VIEW, DROP_VIEW),
        migrations.RunPython(normalize_deadlines, migrations.RunPython.noop),
    ]
