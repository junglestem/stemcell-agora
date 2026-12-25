"""Skipped beats, counted when each boundary closes.

The every-beat baseline is one full write per current record per beat. A beat
the keeper did not poll, because cadence is above one beat or a server wait
defers the poll, avoids that many full writes. The count is stored on the
state row. A later cadence change or the end of the wait does not recompute it.

The decision is recorded from the schedule that governs the boundary, while
that boundary is still open. Accounting uses the record when a cadence or
deadline change lands after the tolerance window. A change that lands before
the window still governs the boundary.

The first time a row is seen, the cursor starts at the last closed boundary
and nothing is counted. A gap of more than one beat is time the worker was
down: the cursor jumps, and those beats are not credited. A beat the keeper
would have polled, including a late one-times poll, is not a skip. A manual
pin at or under the beat is not a skip, unless a server wait blocks the poll.
The record count is the current pointers at that close, so a later change
does not rewrite it.
"""
from collections import namedtuple
from datetime import timedelta, timezone

from apps.commondata.collector.heartbeat import (
    TOLERANCE, ask, effective_cadence, read_beat, snap_down,
)

_Row = namedtuple("_Row", [
    "key", "enabled", "mode", "cadence", "aligned", "due", "partials", "mark",
    "accounted", "revised", "server_wait",
    "stored_boundary", "stored_mode", "stored_cadence", "stored_due", "stored_mark",
    "stored_partials", "stored_server_wait",
])

_LOAD = """
    SELECT i.integration_key, i.enabled,
           coalesce(i.cadence_mode, 'auto'), i.cadence_seconds, i.aligned_beat_seconds,
           s.due_at, coalesce(s.partial_retries, 0), s.last_fire_mark,
           s.compression_accounted, s.schedule_revised_at,
           coalesce(s.throttle_streak > 0 OR s.paced_continuation, false),
           s.compression_boundary, s.compression_mode, s.compression_cadence,
           s.compression_due, s.compression_mark, s.compression_partials,
           s.compression_server_wait
    FROM public.collector_integration i
    JOIN public.collector_state s ON s.integration_key = i.integration_key
"""


def account_skipped_beats(connection, moment):
    """Classify the newest closed beat for each integration that has a clock."""
    moment = _aware(moment)
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute(_LOAD)
        rows = [_Row(*row) for row in cursor.fetchall()]
    closed = _last_closed(moment, beat)
    for row in rows:
        _account_one(connection, row, beat, closed)


def remember_governing_schedule(connection, moment):
    """Record the skip decision for the boundary whose window is still open.

    A deadline move in this same wake has already landed. The record is the
    schedule that governs the next boundary, and it stays put once that
    boundary closes.
    """
    moment = _aware(moment)
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute(_LOAD)
        rows = [_Row(*row) for row in cursor.fetchall()]
    upcoming = _last_closed(moment, beat) + timedelta(seconds=beat)
    for row in rows:
        _remember_one(connection, row, beat, upcoming)


def note_schedule_revision(cursor, keys, moment):
    """A cadence or deadline write landed at ``moment``.

    Accounting compares this instant with the closed boundary. A write after
    the tolerance window does not replace the decision already recorded.
    """
    keys = list(dict.fromkeys(key for key in keys if key))
    if not keys:
        return
    cursor.execute("""
        UPDATE public.collector_state
        SET schedule_revised_at = %s
        WHERE integration_key = ANY(%s)
    """, (_aware(moment), keys))


def _aware(moment):
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _optional(moment):
    return None if moment is None else _aware(moment)


def _last_closed(moment, beat):
    """The newest beat boundary whose tolerance window has ended."""
    candidate = snap_down(moment, beat)
    if moment <= candidate + timedelta(seconds=TOLERANCE):
        candidate -= timedelta(seconds=beat)
    return candidate


def _one_beat(accounted, closed, beat):
    return abs((closed - accounted).total_seconds() - beat) <= 1


def _live(row, beat):
    seconds = effective_cadence(row.mode, row.cadence, row.aligned, beat)
    return (
        row.mode or "auto", seconds, _optional(row.due), int(row.partials or 0),
        _optional(row.mark), bool(row.server_wait),
    )


def _stored(row):
    if row.stored_boundary is None or row.stored_cadence is None:
        return None
    return (
        row.stored_mode or "auto", int(row.stored_cadence), _optional(row.stored_due),
        int(row.stored_partials or 0), _optional(row.stored_mark), bool(row.stored_server_wait),
    )


def _account_one(connection, row, beat, closed):
    key = row.key
    accounted = _optional(row.accounted)
    if accounted is not None and closed <= accounted:
        return
    if not row.enabled or accounted is None or not _one_beat(accounted, closed, beat):
        _set_accounted(connection, key, closed)
        return
    boundary = accounted + timedelta(seconds=beat)
    if _governed_skip(row, beat, boundary):
        _add_skips(connection, key, _record_count(connection, key), closed)
    else:
        _set_accounted(connection, key, closed)


def _governed_skip(row, beat, boundary):
    """The decision from the schedule that governed ``boundary``.

    The stored record is that schedule. A revision stamped after the tolerance
    window came too late to govern the boundary, so the live row is ignored.
    Any other change, including one with no stamp, still governs it.
    """
    live = _live(row, beat)
    stored = _stored(row)
    stored_boundary = _optional(row.stored_boundary)
    if stored is None or stored_boundary != boundary or stored == live:
        return _skipped(beat, boundary, *live)
    revised = _optional(row.revised)
    if revised is not None and revised > boundary + timedelta(seconds=TOLERANCE):
        return _skipped(beat, boundary, *stored)
    return _skipped(beat, boundary, *live)


def _remember_one(connection, row, beat, upcoming):
    stored_boundary = _optional(row.stored_boundary)
    accounted = _optional(row.accounted)
    if stored_boundary is not None and stored_boundary != upcoming:
        if accounted is None or stored_boundary > accounted:
            return
    mode, seconds, due, partials, mark, server_wait = _live(row, beat)
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_state
            SET compression_boundary = %s, compression_mode = %s, compression_cadence = %s,
                compression_due = %s, compression_mark = %s, compression_partials = %s,
                compression_server_wait = %s
            WHERE integration_key = %s
        """, (upcoming, mode, seconds, due, mark, partials, server_wait, row.key))


def _skipped(beat, boundary, mode, seconds, due, partials, last_mark, server_wait):
    """A closed boundary the keeper left unpolled on purpose.

    ``seconds`` is the effective cadence. ``server_wait`` is a throttle streak
    or a paced continuation: the deadline is the server's, including on a
    manual pin at or under one beat.
    """
    if partials:
        return False
    if last_mark is not None and abs((_aware(last_mark) - boundary).total_seconds()) <= TOLERANCE:
        return False
    due_at = _optional(due)
    yes, _, _ = ask(
        boundary, beat, due=due_at, mode=mode or "auto", cadence=seconds,
        partial=False, last_mark=_optional(last_mark),
    )
    if yes:
        return False
    if seconds > beat:
        return True
    blocked = due_at is not None and due_at >= boundary + timedelta(seconds=beat)
    if server_wait and blocked:
        return True
    if (mode or "auto") == "manual" or due_at is None:
        return False
    return blocked


def _record_count(connection, key):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT count(*)
            FROM public.facts_record_current AS current
            JOIN public.facts_endpoint AS endpoint ON endpoint.id = current.endpoint_id
            WHERE endpoint.integration_key = %s AND endpoint.dataset <> '_attempt'
        """, (key,))
        return int(cursor.fetchone()[0])


def _set_accounted(connection, key, closed):
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_state
            SET compression_accounted = %s
            WHERE integration_key = %s
        """, (closed, key))


def _add_skips(connection, key, records, closed):
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_state
            SET skipped_full_writes = skipped_full_writes + %s,
                compression_accounted = %s
            WHERE integration_key = %s
        """, (records, closed, key))
