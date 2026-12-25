"""Skipped beats, counted when each boundary closes.

The every-beat baseline is one full write per current record per beat. A beat
the keeper did not poll, because cadence is above one beat or a server wait
defers the poll, avoids that many full writes. The count is stored on the
state row. A later cadence change or the end of the wait does not recompute it.

The first time a row is seen, the cursor starts at the last closed boundary
and nothing is counted. A gap of more than one beat is time the worker was
down: the cursor jumps, and those beats are not credited. A beat the keeper
would have polled, including a late one-times poll, is not a skip. A manual
pin at or under the beat is not a skip. The record count is the current
pointers at that close, so a later change does not rewrite it.
"""
from datetime import timedelta, timezone

from apps.commondata.collector.heartbeat import (
    TOLERANCE, ask, effective_cadence, read_beat, snap_down,
)


def account_skipped_beats(connection, moment):
    """Classify the newest closed beat for each integration that has a clock."""
    moment = _aware(moment)
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute("""
            SELECT i.integration_key, i.enabled,
                   coalesce(i.cadence_mode, 'auto'), i.cadence_seconds, i.aligned_beat_seconds,
                   s.due_at, coalesce(s.partial_retries, 0), s.last_fire_mark,
                   s.compression_accounted
            FROM public.collector_integration i
            JOIN public.collector_state s ON s.integration_key = i.integration_key
        """)
        rows = cursor.fetchall()
    closed = _last_closed(moment, beat)
    for row in rows:
        _account_one(connection, row, beat, closed)


def _aware(moment):
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _last_closed(moment, beat):
    """The newest beat boundary whose tolerance window has ended."""
    candidate = snap_down(moment, beat)
    if moment <= candidate + timedelta(seconds=TOLERANCE):
        candidate -= timedelta(seconds=beat)
    return candidate


def _one_beat(accounted, closed, beat):
    return abs((closed - accounted).total_seconds() - beat) <= 1


def _account_one(connection, row, beat, closed):
    key, enabled, mode, cadence, aligned, due_at, partials, last_mark, accounted = row
    if accounted is not None:
        accounted = _aware(accounted)
        if closed <= accounted:
            return
    if not enabled or accounted is None or not _one_beat(accounted, closed, beat):
        _set_accounted(connection, key, closed)
        return
    boundary = accounted + timedelta(seconds=beat)
    if _skipped(beat, boundary, mode, cadence, aligned, due_at, partials, last_mark):
        _add_skips(connection, key, _record_count(connection, key), closed)
    else:
        _set_accounted(connection, key, closed)


def _skipped(beat, boundary, mode, cadence, aligned, due_at, partials, last_mark):
    """A closed boundary the keeper left unpolled on purpose."""
    if partials:
        return False
    if last_mark is not None and abs((_aware(last_mark) - boundary).total_seconds()) <= TOLERANCE:
        return False
    seconds = effective_cadence(mode, cadence, aligned, beat)
    due = None if due_at is None else _aware(due_at)
    yes, _, _ = ask(
        boundary, beat, due=due, mode=mode or "auto", cadence=seconds,
        partial=False, last_mark=None if last_mark is None else _aware(last_mark),
    )
    if yes:
        return False
    if seconds > beat:
        return True
    if (mode or "auto") == "manual" or due is None:
        return False
    return due >= boundary + timedelta(seconds=beat)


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
