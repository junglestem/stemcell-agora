"""Skipped beats, counted when each boundary closes.

The every-beat baseline is one full write per current record per beat. A beat
the keeper did not poll, because cadence is above one beat or a server wait
defers the poll, avoids that many full writes. The count is stored on the
state row. A later cadence change or the end of the wait does not recompute it.

The schedule that governs a boundary is the revision in effect when that
boundary's window closes. Every save, dispatch observation, mark, and
settlement appends an interval at the moment it takes effect. A later write
does not replace an earlier one, and a write after the window does not govern
the boundary. A settlement revision is stamped when it is written under the
row and clock locks, not when the poll returns.

Each credited beat is its own row, one per endpoint, stamped with that
boundary. The credit is the records that endpoint held. It is not an
observation. Compression counts the snapshots and Dittos
``retained_observation_sql`` keeps, plus a standoff credit while that
endpoint still holds a snapshot observed at or before the beat. The credit
comes from the cadence record at the close. A current pointer inside
retention is a snapshot. A full row kept only as a Ditto payload anchor is
not, and another endpoint's snapshot does not keep the credit.

The first time a row is seen, the cursor starts at the last closed boundary
and nothing is counted. A gap of more than one beat is time the worker was
down: the cursor jumps, and those beats are not credited. A beat the keeper
would have polled, including a late one-times poll, is not a skip. A manual
pin at or under the beat is not a skip, unless a server wait blocks the poll.
The record count is the current pointers at that close, so a later change
does not rewrite it.
"""
from datetime import timedelta, timezone

from apps.commondata.collector.heartbeat import (
    TOLERANCE, ask, effective_cadence, read_beat, snap_down,
)

_LOAD = """
    SELECT i.integration_key, i.enabled, s.compression_accounted
    FROM public.collector_integration i
    JOIN public.collector_state s ON s.integration_key = i.integration_key
"""


def account_skipped_beats(connection, moment):
    """Classify the newest closed beat for each integration that has a clock."""
    moment = _aware(moment)
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute(_LOAD)
        rows = cursor.fetchall()
    closed = _last_closed(moment, beat)
    for key, enabled, accounted in rows:
        _account_one(connection, key, enabled, accounted, beat, closed)


def remember_governing_schedule(connection, moment):
    """Observe the schedule in effect now, for the boundary that is still open.

    A deadline move in this same wake has already landed. An observation that
    matches the latest interval does not move that interval's effective time,
    so a later pass cannot hide a change that already took effect.
    """
    moment = _aware(moment)
    with connection.cursor() as cursor:
        cursor.execute("SELECT integration_key FROM public.collector_state")
        keys = [row[0] for row in cursor.fetchall()]
        record_live_schedule(cursor, keys, moment)


def record_live_schedule(cursor, keys, moment):
    """Append the schedule that takes effect at ``moment``.

    The row is the integration and state as they stand in this transaction,
    after the cadence or deadline write. A repeat of the latest interval is
    not a new one: the earlier effective time still governs.
    """
    moment = _aware(moment)
    keys = list(dict.fromkeys(key for key in keys if key))
    if not keys:
        return
    beat = read_beat(cursor)
    cursor.execute("""
        SELECT i.integration_key, coalesce(i.cadence_mode, 'auto'), i.cadence_seconds,
               i.aligned_beat_seconds, s.due_at, s.last_fire_mark,
               coalesce(s.partial_retries, 0),
               coalesce(s.throttle_streak > 0 OR s.paced_continuation, false)
        FROM public.collector_integration i
        JOIN public.collector_state s ON s.integration_key = i.integration_key
        WHERE i.integration_key = ANY(%s)
    """, (keys,))
    for key, mode, cadence, aligned, due, mark, partials, server_wait in cursor.fetchall():
        seconds = effective_cadence(mode, cadence, aligned, beat)
        _insert_revision(
            cursor, key, moment, mode, seconds, due, mark, partials, server_wait,
        )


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


def _schedule(mode, cadence, due, mark, partials, server_wait):
    return (
        mode or "auto", int(cadence), _optional(due), _optional(mark),
        int(partials or 0), bool(server_wait),
    )


def _latest_revision(cursor, key):
    cursor.execute("""
        SELECT mode, cadence_seconds, due_at, last_fire_mark, partial_retries, server_wait
        FROM public.collector_schedule_revision
        WHERE integration_key = %s
        ORDER BY effective_at DESC, id DESC
        LIMIT 1
    """, (key,))
    row = cursor.fetchone()
    if row is None:
        return None
    return _schedule(*row)


def _insert_revision(cursor, key, moment, mode, cadence, due, mark, partials, server_wait):
    incoming = _schedule(mode, cadence, due, mark, partials, server_wait)
    if _latest_revision(cursor, key) == incoming:
        return
    cursor.execute("""
        INSERT INTO public.collector_schedule_revision
            (integration_key, effective_at, mode, cadence_seconds, due_at,
             last_fire_mark, partial_retries, server_wait)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    """, (key, moment, *incoming))


def _governing(cursor, key, close):
    """The schedule in effect at ``close``, or ``None`` when none was recorded."""
    cursor.execute("""
        SELECT mode, cadence_seconds, due_at, partial_retries, last_fire_mark, server_wait
        FROM public.collector_schedule_revision
        WHERE integration_key = %s AND effective_at <= %s
        ORDER BY effective_at DESC, id DESC
        LIMIT 1
    """, (key, close))
    row = cursor.fetchone()
    if row is None:
        return None
    mode, cadence, due, partials, mark, server_wait = row
    return _schedule(mode, cadence, due, mark, partials, server_wait)


def _account_one(connection, key, enabled, accounted, beat, closed):
    accounted = _optional(accounted)
    if accounted is not None and closed <= accounted:
        return
    if not enabled or accounted is None or not _one_beat(accounted, closed, beat):
        _set_accounted(connection, key, closed)
        return
    boundary = accounted + timedelta(seconds=beat)
    close = boundary + timedelta(seconds=TOLERANCE)
    with connection.cursor() as cursor:
        revision = _governing(cursor, key, close)
    if revision is None:
        _set_accounted(connection, key, closed)
        return
    mode, seconds, due, mark, partials, server_wait = revision
    if _skipped(beat, boundary, mode, seconds, due, partials, mark, server_wait):
        _add_skips(connection, key, closed)
    else:
        _set_accounted(connection, key, closed)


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


def _set_accounted(connection, key, closed):
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_state
            SET compression_accounted = %s
            WHERE integration_key = %s
        """, (closed, key))


def _retained(fact="fact", endpoint="endpoint"):
    from apps.commondata.collector.stage import retained_observation_sql

    return retained_observation_sql(fact, endpoint)


def snapshot_span_sql():
    """Oldest retained snapshot on each endpoint.

    Standoff credits are beats, not observations. A credit stays only when
    this span still reaches it: the endpoint holds a snapshot from
    ``retained_observation_sql`` observed at or before the beat. An endpoint
    with no such snapshot has no span, so its credits go. The span is not a
    filter on the observations themselves.
    """
    kept = _retained()
    return f"""
        SELECT endpoint.id AS endpoint_id,
               endpoint.integration_key,
               MIN(fact.observed_at) FILTER (WHERE fact.marker = '') AS opened_at
        FROM public.facts_fact AS fact
        JOIN public.facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
        WHERE {kept}
        GROUP BY endpoint.id, endpoint.integration_key
        HAVING MIN(fact.observed_at) FILTER (WHERE fact.marker = '') IS NOT NULL
    """


def stored_observation_counts_sql():
    """Snapshots and Ditto markers retention kept. Every one of them counts."""
    kept = _retained()
    return f"""
        SELECT endpoint.integration_key,
               count(*) FILTER (WHERE fact.marker = '') AS full_writes,
               count(*) FILTER (WHERE fact.marker = 'ditto') AS stored_dittos
        FROM public.facts_fact AS fact
        JOIN public.facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
        WHERE {kept}
        GROUP BY endpoint.integration_key
    """


def standoff_credit_counts_sql():
    """Standoff credits the retained snapshots still reach."""
    opened = snapshot_span_sql()
    return f"""
        SELECT opened.integration_key,
               coalesce(sum(credit.credits), 0) AS skipped_full_writes
        FROM ({opened}) AS opened
        JOIN public.collector_compression_credit AS credit
          ON credit.endpoint_id = opened.endpoint_id
         AND credit.effective_at >= opened.opened_at
        GROUP BY opened.integration_key
    """


def retain_compression_window(cursor, key):
    """Drop standoff credits a retained snapshot no longer reaches.

    Call after fact pruning. The credit stays when its endpoint still holds
    a snapshot from ``retained_observation_sql`` observed at or before the
    beat. No such snapshot means the credit goes, even if another endpoint
    still holds an older row.
    """
    if not key:
        return
    opened = snapshot_span_sql()
    cursor.execute(
        f"""
        DELETE FROM public.collector_compression_credit AS credit
        WHERE credit.integration_key = %s
          AND NOT EXISTS (
              SELECT 1
              FROM ({opened}) AS opened
              WHERE opened.endpoint_id = credit.endpoint_id
                AND credit.effective_at >= opened.opened_at
          )
        """,
        (key,),
    )


def _add_skips(connection, key, closed):
    """Credit ``closed`` per endpoint, for the records that endpoint held then."""
    with connection.cursor() as cursor:
        cursor.execute("""
            WITH counted AS (
                SELECT endpoint.integration_key, endpoint.id AS endpoint_id, count(*) AS credits
                FROM public.facts_record_current AS current
                JOIN public.facts_endpoint AS endpoint ON endpoint.id = current.endpoint_id
                WHERE endpoint.integration_key = %s AND endpoint.dataset <> '_attempt'
                GROUP BY endpoint.integration_key, endpoint.id
            ),
            total AS (
                SELECT coalesce(sum(credits), 0) AS credits FROM counted
            ),
            credited AS (
                UPDATE public.collector_state AS state
                SET skipped_full_writes = state.skipped_full_writes + total.credits,
                    compression_accounted = %s
                FROM total
                WHERE state.integration_key = %s
                RETURNING state.integration_key
            )
            INSERT INTO public.collector_compression_credit
                (integration_key, endpoint_id, effective_at, credits)
            SELECT counted.integration_key, counted.endpoint_id, %s, counted.credits
            FROM counted
            WHERE EXISTS (SELECT 1 FROM credited)
            ON CONFLICT (endpoint_id, effective_at) DO NOTHING
        """, (key, closed, key, closed))
