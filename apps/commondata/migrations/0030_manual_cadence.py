"""Pin a tuned automatic cadence to the manual setting it had already reached.

An automatic row follows the system heartbeat. A row whose old rung was longer
than that beat keeps the rung as a manual cadence, so Porkbun- and
GoDaddy-class integrations do not jump back to the heartbeat. A row already on
the beat stays automatic. Manual rows are left alone.

The schedule revision is appended after the pin, so a boundary that is still
open is governed by the manual cadence. A boundary that already closed keeps
the revision that was in effect then.
"""
from datetime import datetime, timezone

from django.db import migrations

from apps.commondata.collector.heartbeat import DEFAULT_BEAT, MAX_AUTO_SECONDS, read_beat


def _legacy_rung(cadence_seconds, aligned_beat_seconds, beat):
    """The cadence the removed tuner would have been polling."""
    beat = beat if isinstance(beat, int) and beat > 0 else DEFAULT_BEAT
    aligned = aligned_beat_seconds if isinstance(aligned_beat_seconds, int) and aligned_beat_seconds > 0 else beat
    multiple = max(1, (int(cadence_seconds or 0) + aligned - 1) // aligned)
    top = max(1, MAX_AUTO_SECONDS // beat)
    return min(multiple, top) * beat


def pin_tuned_cadence(apps, schema_editor):
    from apps.commondata.collector.compression import record_live_schedule

    with schema_editor.connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute("""
            SELECT integration_key, coalesce(cadence_mode, 'auto'), cadence_seconds, aligned_beat_seconds
            FROM public.collector_integration
        """)
        for key, mode, seconds, aligned in cursor.fetchall():
            if mode == "manual":
                continue
            rung = _legacy_rung(seconds, aligned, beat)
            if rung == beat:
                continue
            cursor.execute("""
                UPDATE public.collector_integration
                SET cadence_mode = 'manual', cadence_seconds = %s
                WHERE integration_key = %s AND coalesce(cadence_mode, 'auto') <> 'manual'
            """, (rung, key))
        cursor.execute("SELECT integration_key FROM public.collector_state")
        keys = [row[0] for row in cursor.fetchall()]
        record_live_schedule(cursor, keys, datetime.now(timezone.utc))


class Migration(migrations.Migration):
    dependencies = [("commondata", "0029_facts_fact_latest_cycle")]
    operations = [
        migrations.RunPython(pin_tuned_cadence, migrations.RunPython.noop),
    ]
