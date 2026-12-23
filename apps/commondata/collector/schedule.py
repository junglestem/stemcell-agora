"""Schedule ``collector_integration`` rows from one collector dispatch.

Dispatch groups candidates for the keeper's mark. Each poll rechecks the current
row after credential resolution. Ordinary marks have a five-second window.
The invocation guard also enforces any server floor. Manual pins and coverage
retries use their own deadlines.

Settled Ditto captures tune the ordinary cadence. Throttles and continuations
schedule a separate wait measured from completion. Each poll records its real
start and finish, and stages data only in its configured intake scope.
"""
import inspect
import json
import math
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from django.db import OperationalError, connections, transaction
from psycopg.types.json import Jsonb

from apps.commondata.capture_health import refresh_capture_stats
from apps.commondata.collector import vault
from apps.commondata.collector.health import reconcile_integration_health
from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.heartbeat import (
    MAX_WORKERS, TOLERANCE, ask, effective_cadence, floor_due, nearest_beat, next_auto_due, read_beat,
    snap_down, snap_up, step_cadence,
)
from apps.commondata.collector.http import Http
from apps.commondata.collector.pollers.qbo_auth import CLIENT_ENV, KEY_ENV
from apps.commondata.collector.project import guard, guard_text, secret_values
from apps.commondata.collector.stage import Outcome, Record, stage_records

# Serializes a deadline rebase with a poll that is finishing. Dispatch's overlap
# lock is 118102 and is taken first; this one is taken while that row lock is held.
CLOCK_LOCK = 118103

# The dispatch connection is one session. Cohort threads borrow it for the start
# database work. The enclosing transaction carries the keeper locks through
# invocation while the network reads overlap.
_CONNECTION_GATE = threading.Lock()

LOAD = """
    SELECT i.integration_key, i.enabled, i.cadence_seconds, i.timeout_seconds, i.credential_env, i.settings,
           i.org_node_id::text, i.rbac_domain, i.public, i.target_scope, i.rate_limit_per_minute,
           s.due_at, s.cursor, s.consecutive_failures, s.throttle_streak,
           i.cadence_mode, i.aligned_beat_seconds,
           coalesce(s.partial_retries, 0), coalesce(s.waiting_for_reset, false), i.xmin::text,
           s.last_fire_mark, s.integration_key IS NOT NULL
    FROM public.collector_integration i
    LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
"""
LOAD_ONE = LOAD + " WHERE i.integration_key = %s"


def throttle_after(error_class, retry_after):
    """The wait a failure imposes, or ``None`` when the row should come back at its cadence."""
    if retry_after is not None:
        return retry_after
    if error_class == "HTTP_429" or (isinstance(error_class, str) and error_class.endswith("_429")):
        return 0
    return None


def backoff_seconds(cadence, streak, retry_after):
    """The wait before the beat snap. A server hint is never shortened.

    ``streak`` counts throttles the scheduler has already deferred. It does not multiply this
    wait. The scheduler applies the server floor separately from automatic cadence. A pre-policy failure count is not an input.
    """
    del streak
    if retry_after is None:
        return int(cadence)
    return max(int(cadence), int(math.ceil(retry_after)))


def _as_utc(moment):
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _clock_lock(cursor):
    """Hold through the deadline write. Released when the transaction ends."""
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (CLOCK_LOCK,))


def _lock_row(cursor, key, *, nowait=False):
    """The integration row, before the clock lock. The sidecar already holds this lock."""
    cursor.execute(
        "SELECT cadence_seconds FROM public.collector_integration WHERE integration_key = %s FOR UPDATE"
        + (" NOWAIT" if nowait else ""),
        (key,),
    )


def _reload_clock(cursor, row):
    """The cadence and beat committed before this finish.

    The owner can save a pin or the beat while this poll is on the network. The
    in-memory row is the clock from when the poll started.
    """
    cursor.execute(
        """
        SELECT COALESCE(i.cadence_mode, 'auto'), i.cadence_seconds, i.aligned_beat_seconds,
               COALESCE(s.consecutive_dittos, 0)
        FROM public.collector_integration i
        LEFT JOIN public.collector_state s USING (integration_key)
        WHERE i.integration_key = %s
        """,
        (row["key"],),
    )
    mode, cadence, aligned, dittos = cursor.fetchone()
    row["consecutive_dittos"] = dittos
    row["cadence_mode"] = mode
    row["cadence"] = int(cadence)
    row["aligned_beat"] = int(aligned)
    row["beat"] = read_beat(cursor)


def rebase_ordinary_deadlines(cursor, now, *, only_key=None):
    """Move pending cadence deadlines onto the clock the owner just saved.

    A server wait stays where the server put it. A partial retry that is already
    sooner than the new deadline stays too. ``only_key`` limits a cadence pin to
    that row; a beat change passes none and rebases every ordinary deadline.

    The clock lock is held until the caller's transaction commits. A poll that
    finishes in that window waits, then schedules from the saved clock instead of
    writing the deadline it computed when it started.
    """
    _clock_lock(cursor)
    beat = read_beat(cursor)
    now = _as_utc(now)
    cursor.execute("""
        SELECT i.integration_key, i.cadence_mode, i.cadence_seconds, i.aligned_beat_seconds,
               s.due_at, COALESCE(s.throttle_streak, 0), COALESCE(s.waiting_for_reset, false),
               COALESCE(s.partial_retries, 0),
               (SELECT max(r.started_at) FROM public.collector_run r
                WHERE r.integration_key = i.integration_key)
        FROM public.collector_integration i
        JOIN public.collector_state s ON s.integration_key = i.integration_key
        WHERE s.due_at IS NOT NULL
          AND (%s::text IS NULL OR i.integration_key = %s)
    """, (only_key, only_key))
    for key, mode, cadence, aligned, due_at, streak, waiting, partials, anchor in cursor.fetchall():
        if streak or waiting:
            continue
        seconds = effective_cadence(mode or "auto", cadence, aligned, beat)
        manual = (mode or "auto") == "manual"
        due_at = _as_utc(due_at)
        if anchor is None:
            anchor = now
            # No poll to measure from. Shorten a leftover deadline, and do not push one out.
            provisional = True
        else:
            anchor = _as_utc(anchor)
            provisional = False
        new_due = anchor + timedelta(seconds=seconds) if manual else next_auto_due(anchor, seconds, beat)
        if (provisional or partials) and due_at <= new_due:
            continue
        if new_due != due_at:
            cursor.execute(
                "UPDATE public.collector_state SET due_at = %s WHERE integration_key = %s",
                (new_due, key),
            )


def defer_missed_auto(connection, moment, only_keys=None):
    """Move a beat-aligned automatic deadline this wake has already missed.

    ``only_keys`` limits the move to those integrations. The other rows stay,
    including a cohort member that still made this cut.

    The next poll is the next boundary after ``moment``. A wake within five
    seconds of a boundary takes that cut, and this does not move it. A deadline
    still inside that window stays. A manual pin, a partial retry, and any other
    off-grid due stay where they are. A snapped server wait is on the beat, so
    one more than five seconds behind moves forward with the ordinary rows. The
    server flag is left set. Each write holds the integration row and then the
    clock lock, the same order as a poll finishing and as the sidecar rebase.
    """
    moment = _as_utc(moment)
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
    if _near_beat(moment, beat):
        return
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT s.integration_key, s.due_at
            FROM public.collector_state s
            JOIN public.collector_integration i ON i.integration_key = s.integration_key
            WHERE i.enabled
              AND coalesce(i.cadence_mode, 'auto') <> 'manual'
              AND s.due_at IS NOT NULL
              AND s.due_at < %s
              AND coalesce(s.partial_retries, 0) = 0
        """, (moment,))
        missed = []
        for key, due in cursor.fetchall():
            if only_keys is not None and key not in only_keys:
                continue
            due = _as_utc(due).replace(microsecond=0)
            if (moment - due).total_seconds() <= TOLERANCE:
                continue
            if snap_down(due, beat) == due:
                missed.append(key)
    for key in missed:
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                _lock_row(cursor, key)
                _clock_lock(cursor)
                beat = read_beat(cursor)
                nxt = snap_up(moment, beat)
                cursor.execute("""
                    SELECT coalesce(i.cadence_mode, 'auto'), i.enabled, s.due_at,
                           coalesce(s.partial_retries, 0)
                    FROM public.collector_integration i
                    JOIN public.collector_state s ON s.integration_key = i.integration_key
                    WHERE i.integration_key = %s
                """, (key,))
                row = cursor.fetchone()
                if row is None:
                    continue
                mode, enabled, due, partials = row
                if not enabled or mode == "manual" or partials or due is None:
                    continue
                due = _as_utc(due).replace(microsecond=0)
                if (moment - due).total_seconds() <= TOLERANCE or snap_down(due, beat) != due:
                    continue
                cursor.execute(
                    "UPDATE public.collector_state SET due_at = %s WHERE integration_key = %s",
                    (nxt, key),
                )


def normalize_legacy_deadlines(connection):
    """Put deadlines written before the beat onto it.

    An ordinary automatic deadline moves to the nearest boundary. A tie moves
    forward. An active server wait, including one that is also a partial retry,
    snaps to the first boundary at or after its stored time and is not shortened.
    A genuine partial retry stays off the grid. A manual pin is left alone.
    Disabled automatic rows are included, so a later enable is already on the beat.
    """
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute("""
            SELECT i.integration_key, coalesce(i.cadence_mode, 'auto'),
                   s.due_at, coalesce(s.throttle_streak, 0),
                   coalesce(s.waiting_for_reset, false), coalesce(s.partial_retries, 0)
            FROM public.collector_integration i
            JOIN public.collector_state s ON s.integration_key = i.integration_key
            WHERE s.due_at IS NOT NULL
        """)
        pending = cursor.fetchall()
    for key, mode, due, streak, waiting, partials in pending:
        if mode == "manual" or due is None:
            continue
        target = _normalized_due(_as_utc(due), beat, streak, waiting, partials)
        if target is None or target == _as_utc(due):
            continue
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                _lock_row(cursor, key)
                _clock_lock(cursor)
                beat = read_beat(cursor)
                cursor.execute("""
                    SELECT coalesce(i.cadence_mode, 'auto'), s.due_at,
                           coalesce(s.throttle_streak, 0), coalesce(s.waiting_for_reset, false),
                           coalesce(s.partial_retries, 0)
                    FROM public.collector_integration i
                    JOIN public.collector_state s ON s.integration_key = i.integration_key
                    WHERE i.integration_key = %s
                """, (key,))
                row = cursor.fetchone()
                if row is None:
                    continue
                mode, due, streak, waiting, partials = row
                if mode == "manual" or due is None:
                    continue
                due = _as_utc(due)
                target = _normalized_due(due, beat, streak, waiting, partials)
                if target is None or target == due:
                    continue
                cursor.execute(
                    "UPDATE public.collector_state SET due_at = %s WHERE integration_key = %s",
                    (target, key),
                )


def _normalized_due(due, beat, streak, waiting, partials):
    """The beat this stored deadline should use, or ``None`` to leave it."""
    if partials and not waiting and not streak:
        return None
    if waiting or streak:
        return snap_up(due, beat)
    return nearest_beat(due, beat)


def _recorded_at(now, completed):
    """When the attempt finishes. A throttle is counted from here, not from the tick that started it."""
    moment = datetime.now(timezone.utc) if completed is None else completed()
    if not isinstance(moment, datetime):
        return now
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment if moment > now else now


def _invocation(now, wall):
    """The whole second a poll starts. Direct callers keep the ``now`` they passed."""
    if wall is None:
        return _as_utc(now)
    moment = _as_utc(wall()).replace(microsecond=0)
    return moment


def _same_boundary(row, stamp, beat):
    """An automatic deadline that is this beat. A manual pin and a partial retry are not."""
    if (row.get("cadence_mode") or "auto") == "manual":
        return False
    due = row.get("due_at")
    if due is None:
        return False
    due = _as_utc(due).replace(microsecond=0)
    stamp = _as_utc(stamp).replace(microsecond=0)
    return due == stamp and snap_down(due, beat) == due


def _closed(floor, wall):
    """When the poll returned. Without a wall clock the run is closed at ``floor``.

    The floor is the run's actual start. Truncating it would put the finish
    before a start that kept its microseconds.
    """
    if wall is None:
        return floor
    moment = _as_utc(wall())
    return moment if moment >= floor else floor


def _near_beat(moment, beat):
    """True when ``moment`` is within five seconds of a beat boundary."""
    moment = _as_utc(moment)
    down = snap_down(moment, beat)
    up = snap_up(moment, beat)
    if abs((moment - down).total_seconds()) <= TOLERANCE:
        return True
    return up != down and abs((moment - up).total_seconds()) <= TOLERANCE


def housekeep(connection, now, log=None):
    """Refresh capture stats and reconcile integration health. A poll is not required."""
    # Snapshot only. capture_mode is not read, so this does not change what a poll writes.
    try:
        refresh_capture_stats(connection, now)
    except Exception as exc:
        if log:
            log(f"collector capture stats failed {type(exc).__name__}")
    try:
        reconcile_integration_health(connection, now)
    except Exception as exc:
        # A bookkeeping failure must not drop the rest of the tick. Tests pass no log
        # and see the traceback; the worker logs the type and tries again next wake.
        if log:
            log(f"collector health events failed {type(exc).__name__}")
        else:
            raise


def cycle(connection, *, now, environ, registry, transport=None, sleep=None, prober=None, log=None, clock=None, completed=None, wall=None, warmed=None):
    """Poll every integration the keeper accepts. Returns whether any was selected.

    ``now`` is the ask. The wall clock is the guard and is not a second ask.
    The poller's clock is the keeper's mark. Automatic rows that share a mark
    are started together on it. The load can leave that mark's five-second
    window. Those rows are then deferred to the next beat instead of being
    started on the later read. A slow
    poll does not move the next of those starts off the mark. Each entry binds
    its call, then the start decision reloads the row under the row and clock
    locks and stages the start. The invocation then asks the keeper and checks
    the server floor before making the call. Only an entry that has left
    the window is deferred. A manual pin and a partial retry start after the
    cohort, at their own mark. ``warmed`` is credentials already resolved for
    this wake.
    """
    # The ask is the moment the worker brought to this call. Reading the wall
    # clock here would let the load itself move the decision. The guard later
    # in the attempt is the clock that can refuse the call.
    ask_at = _as_utc(now)
    with connection.cursor() as cursor:
        cursor.execute(LOAD + " ORDER BY i.integration_key")
        rows = cursor.fetchall()
        beat = read_beat(cursor)
    due = []
    for raw in rows:
        if not raw[1]:
            continue
        row = _integration(raw)
        row["beat"] = beat
        row["partial"] = _row_partial(row)
        yes, _gap, mark = _consult(row, ask_at)
        if not yes or mark is None:
            continue
        row["mark"] = _as_utc(mark).replace(microsecond=0)
        due.append(row)
    groups = {}
    order = []
    for row in due:
        if row["mark"] not in groups:
            groups[row["mark"]] = []
            order.append(row["mark"])
        groups[row["mark"]].append(row)
    missed = False
    for mark in order:
        members = groups[mark]
        cohort = [row for row in members if _on_auto_mark(row, mark)]
        rest = [row for row in members if row not in cohort]
        rest.sort(key=lambda row: row["key"])
        shared = len(cohort) >= 2
        if shared:
            try:
                if _attempt_together(
                    connection, cohort, now=mark, environ=environ, registry=registry,
                    transport=transport, sleep=sleep, prober=prober, log=log, clock=clock,
                    completed=completed, wall=wall, warmed=warmed,
                ) == "missed":
                    missed = True
            except Exception as exc:
                # Recording a failure can itself fail. The other rows and the heartbeat still run.
                if log:
                    log(f"collector cohort failed {type(exc).__name__}")
        pending = rest if shared else cohort + rest
        for row in pending:
            try:
                if _attempt(
                    connection, row, now=mark, environ=environ, registry=registry,
                    transport=transport, sleep=sleep, prober=prober, log=log, clock=clock,
                    completed=completed, wall=wall, warmed=warmed,
                ) == "missed":
                    missed = True
            except Exception as exc:
                if log:
                    log(f"collector {row['key']} failed {type(exc).__name__}")
    if missed:
        # Inside the window this would no-op. The wall clock has left it, so the
        # next boundary is the one stored.
        defer_missed_auto(connection, wall() if wall is not None else ask_at)
    housekeep(connection, now, log)
    # The bakeoff does not run here. This process has no composer settings, no
    # moab_ro login, and its owner reads sit on the dummy default database.
    # The deployed web process runs the queued tune on the web database layout.
    return bool(due)


def _json(value):
    if isinstance(value, str):
        return json.loads(value)
    return value


def _integration(raw):
    return {
        "key": raw[0],
        "cadence": raw[2],
        "timeout": raw[3],
        "credential_env": list(raw[4] or []),
        "settings": _json(raw[5]) or {},
        "org_node_id": raw[6],
        "rbac_domain": raw[7],
        "public": bool(raw[8]),
        "target_scope": _json(raw[9]) or {},
        "rate_limit_per_minute": raw[10],
        "due_at": raw[11],
        "cursor": _json(raw[12]),
        "failures": raw[13] or 0,
        "throttle_streak": raw[14] or 0,
        "cadence_mode": raw[15] or "auto",
        "aligned_beat": raw[16] or 300,
        "partial_retries": raw[17] or 0,
        "waiting_for_reset": bool(raw[18]),
        "revision": raw[19],
        "last_fire_mark": raw[20],
        "has_state": raw[21],
        "secrets": [],
    }


def _row_partial(row):
    """A coverage retry that is not also a server wait. Those stay off the beat."""
    return bool(row.get("partial_retries")) and not row.get("waiting_for_reset") and not row.get("throttle_streak")


def _on_auto_mark(row, mark):
    """An automatic beat mark. A manual pin and a partial retry are not one."""
    if (row.get("cadence_mode") or "auto") == "manual" or row.get("partial"):
        return False
    mark = _as_utc(mark).replace(microsecond=0)
    return snap_down(mark, row["beat"]) == mark


def _server_wait(row):
    return bool(row["waiting_for_reset"] or row["throttle_streak"])


def _consult(row, moment):
    """The keeper's answer for this row. A stored due that was already spent is not a second yes."""
    beat = int(row.get("beat") or 300)
    mode = row.get("cadence_mode") or "auto"
    seconds = effective_cadence(mode, row.get("cadence"), row.get("aligned_beat"), beat)
    due = None if row.get("due_at") is None else _as_utc(row["due_at"])
    return ask(
        moment, beat, due=due, mode=mode, cadence=seconds, partial=bool(row.get("partial")),
        last_mark=row["last_fire_mark"], server_wait=_server_wait(row),
    )


def _secrets(credentials, runtime):
    """Environment values plus credentials issued inside the poll. Order does not matter; blanks are dropped."""
    values = secret_values(credentials)
    for value in runtime or []:
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return list(dict.fromkeys(values))


def _attempt(connection, row, *, now, environ, registry, transport, sleep, prober, log, clock, completed, wall=None, warmed=None, started=None):
    ctx = _open_poll(
        connection, row, now=now, environ=environ, registry=registry, transport=transport,
        sleep=sleep, prober=prober, log=log, clock=clock, completed=completed, wall=wall,
        warmed=warmed, started=started,
    )
    if ctx == "missed":
        return "missed"
    if ctx is None:
        return None
    result = _finish_entry(ctx)
    return "missed" if result == "missed" else None


class _MissedEntry:
    """An invocation that found the boundary second already gone. Not a poll result."""


class _HeldPoll:
    """The prepared invocation was refused."""


_MISSED_ENTRY = _MissedEntry()
_HELD = _HeldPoll()


def _attempt_together(connection, rows, **kwargs):
    """Start every poll still on the cut, then record each result.

    QuickBooks runs on the caller's thread. The network reads overlap. Each entry
    reads the clock and starts, or is deferred, as one step. A member that misses
    the cut does not cancel a member that is still on it. Each run stores its own
    invocation. Recording stays on this thread, in key order.
    """
    log = kwargs.get("log")
    wall = kwargs.get("wall")
    now = kwargs["now"]
    prepared = []
    missed_keys = []
    results = {}
    for row in sorted(rows, key=lambda row: row["key"] == "quickbooks"):
        try:
            ctx = _open_poll(connection, row, **kwargs)
        except Exception as exc:
            if log:
                log(f"collector {row['key']} failed {type(exc).__name__}")
            continue
        if ctx == "missed":
            missed_keys.append(row["key"])
        elif ctx is not None:
            prepared.append(ctx)
    # A single transaction keeps each row and the keeper clock locked through
    # invocation. The gate only serializes use of its database connection.
    parallel = MAX_WORKERS - int(any(ctx["row"]["key"] == "quickbooks" for ctx in prepared))
    threads = []
    with transaction.atomic(using=connection.alias):
        try:
            for ctx in prepared:
                if ctx["row"]["key"] == "quickbooks":
                    _stash_read(ctx, results)
                    continue
                if len(threads) == parallel:
                    threads.pop(0).join()
                thread = threading.Thread(
                    target=_stash_read, args=(ctx, results), name=f"collector-{ctx['row']['key']}",
                )
                thread.start()
                threads.append(thread)
        finally:
            for thread in threads:
                thread.join()
        for ctx in prepared:
            key = ctx["row"]["key"]
            if key not in results:
                results[key] = (_HELD, None, None)
                if ctx.get("invoked"):
                    results[key] = (None, RuntimeError("collector poll did not return"), ctx["started"])
            _settle_start(ctx, results[key])
    ran = False
    for ctx in sorted(prepared, key=lambda item: item["row"]["key"]):
        key = ctx["row"]["key"]
        read = results[key]
        if read[0] is _MISSED_ENTRY:
            missed_keys.append(key)
            continue
        if read[0] is _HELD:
            continue
        # The poll was entered. A later recording failure must not defer this member.
        ran = True
        try:
            _close_poll(ctx, *read)
        except Exception as exc:
            if log:
                log(f"collector {key} failed {type(exc).__name__}")
    if missed_keys:
        # Only these members. A sibling that already ran keeps the deadline it stored.
        defer_missed_auto(connection, wall() if wall is not None else now, only_keys=set(missed_keys))
    if missed_keys and not ran:
        return "missed"
    return None


def _finish_entry(ctx):
    """Invoke one prepared poll on this thread."""
    try:
        with transaction.atomic(using=ctx["connection"].alias):
            read = _read_poll(ctx)
            _settle_start(ctx, read)
    except Exception as exc:
        log = ctx["log"]
        if log:
            log(f"collector {ctx['row']['key']} failed {type(exc).__name__}")
        return None
    if read[0] is _MISSED_ENTRY:
        return "missed"
    if read[0] is _HELD:
        return None
    try:
        _close_poll(ctx, *read)
    except Exception as exc:
        log = ctx["log"]
        if log:
            log(f"collector {ctx['row']['key']} failed {type(exc).__name__}")
    return None


def _stash_read(ctx, results):
    results[ctx["row"]["key"]] = _read_poll(ctx)


def warm_boundary(connection, target, environ, warmed, wall=None):
    """Resolve credentials for the automatic rows due on ``target``. No run is inserted.

    The wake clock already counts this read from the tick. A row already present
    in ``warmed`` is not resolved again.
    """
    if wall is not None:
        wall.running()
    target = _as_utc(target).replace(microsecond=0)
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT i.integration_key, i.credential_env, s.due_at, i.xmin::text
            FROM public.collector_integration i
            JOIN public.collector_state s ON s.integration_key = i.integration_key
            WHERE i.enabled
              AND coalesce(i.cadence_mode, 'auto') <> 'manual'
              AND coalesce(s.partial_retries, 0) = 0
              AND s.due_at IS NOT NULL
            ORDER BY i.integration_key
        """)
        due = [
            (key, list(names or []), revision)
            for key, names, at, revision in cursor.fetchall()
            if _as_utc(at).replace(microsecond=0) == target
        ]
    for key, names, revision in due:
        _cached_credentials(
            connection, {"key": key, "credential_env": names, "revision": revision}, environ, warmed,
        )


def _cached_credentials(connection, row, environ, warmed):
    """``(kind, payload)`` for this integration. ``warmed`` remembers the pair for the wake."""
    key = row["key"]
    names = (*CLIENT_ENV, KEY_ENV) if key == "quickbooks" else row["credential_env"]
    cache_key = (key, row.get("revision"), tuple(names))
    if warmed is not None and cache_key in warmed:
        return warmed[cache_key]
    try:
        result = ("ok", vault.resolve(connection, key, names, environ))
    except NotConfigured as exc:
        result = ("not_configured", exc)
    except PollError as exc:
        result = ("poll_error", exc)
    except Exception as exc:
        result = ("error", PollError(type(exc).__name__))
    if warmed is not None:
        warmed[cache_key] = result
    return result


def _drop_run(connection, run_id):
    """Remove a run that never started. A finished run stays for its own record."""
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM public.collector_run WHERE id = %s AND finished_at IS NULL",
                (run_id,),
            )


def _insert_run(connection, key, started):
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.collector_run (integration_key, started_at) VALUES (%s, %s) RETURNING id",
                (key, started),
            )
            return cursor.fetchone()[0]


def _open_poll(connection, row, *, now, environ, registry, transport, sleep, prober, log, clock, completed, wall, warmed=None, started=None):
    """Resolve credentials for one opened poll. ``None`` means it will not be called.

    ``"missed"`` means the boundary's second was left before preparation finished.
    A poll that can still be called does not record its mark here. The invocation
    records that mark, after signature binding. ``now`` stays the scheduled cut.
    """
    with _CONNECTION_GATE:
        return _open_prepared(
            connection, row, now=now, environ=environ, registry=registry, transport=transport,
            sleep=sleep, prober=prober, log=log, clock=clock, completed=completed, wall=wall,
            warmed=warmed, started=started,
        )


def _open_prepared(connection, row, *, now, environ, registry, transport, sleep, prober, log, clock, completed, wall, warmed=None, started=None):
    """Credential resolution and the early refuse. The connection gate is already held."""
    key = row["key"]
    try:
        poller = registry[key]
    except KeyError:
        poller = None
    credentials = None
    cred_error = None
    if poller is not None:
        kind, payload = _cached_credentials(connection, row, environ, warmed)
        if kind == "ok":
            credentials = payload
        else:
            cred_error = (kind, payload)
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            _lock_row(cursor, key)
            _clock_lock(cursor)
            cursor.execute(LOAD_ONE, (key,))
            raw = cursor.fetchone()
            if raw is None or not raw[1]:
                return None
            current = _integration(raw)
            current["beat"] = read_beat(cursor)
            current["partial"] = _row_partial(current)
        mark = row.get("mark") or now
        if not _same_row(current, row):
            # The prepared credentials and cohort belong to an obsolete row.
            # The dispatch loop reloads and asks again before using a new answer.
            return None
        moment = _as_utc(wall()) if wall is not None else _as_utc(now)
        yes, _, current_mark = _consult(current, moment)
        if not yes or current_mark != mark:
            if _on_auto_mark(current, mark) and moment > mark + timedelta(seconds=TOLERANCE):
                _arm_refused(connection, row, moment)
                return "missed"
            return None
        started = moment if started is None else started
        # A callable poll spends its yes at the invocation, not here. Recording
        # it now would let a pin release during signature binding keep the call.
        if poller is not None and cred_error is None:
            run_id = None
        else:
            run_id = _insert_run(connection, key, started)
            _record_mark(connection, row, key, mark)
    finished = _closed(started, wall)
    if poller is None:
        _fail(connection, row, run_id, now, PollError("unknown_integration"), log, completed=completed,
              finished=finished)
        return None
    if cred_error is not None:
        kind, payload = cred_error
        if kind == "not_configured":
            _finish(connection, row, run_id, now, completed=completed, finished=finished,
                    outcome="skipped", error_class=None,
                    failures=row["failures"], success_at=None, store_success=False, cursor_value=None,
                    store_cursor=False, store_error=False)
            if log:
                log(f"collector {key} skipped")
            return None
        _fail(connection, row, run_id, now, payload, log, completed=completed, finished=finished)
        return None
    timeout = (min(5, row["timeout"]), row["timeout"])
    rate = row["rate_limit_per_minute"]
    http = Http(
        transport=transport, timeout=timeout,
        min_interval=(60 / rate) if rate else 0, sleep=sleep, clock=clock,
    )
    row["secrets"] = secret_values(credentials)
    # The web process cannot see the worker's legacy environment. Store names
    # only, so health can select the same credential-dependent catalog.
    row["resolved_credential_names"] = sorted(name for name, value in credentials.items() if value and value.strip())
    ctx = {
        "connection": _real_connection(connection), "row": row, "now": now, "started": started, "wall": wall, "log": log,
        "clock": clock, "completed": completed, "poller": poller,
        "credentials": credentials, "http": http, "timeout": timeout, "sleep": sleep,
        "prober": prober, "caller_atomic": connection.in_atomic_block,
    }
    return ctx


def _same_row(current, row):
    """The reloaded row still matches the attempt. Local secret values are not part of it."""
    return all(field == "secrets" or current[field] == row[field] for field in current)


def _record_mark(connection, row, key, mark):
    """Spend this yes. The caller holds the row lock and the clock lock."""
    arm = row["due_at"] is None and _on_auto_mark(row, mark)
    with connection.cursor() as cursor:
        cursor.execute("""
            INSERT INTO public.collector_state (integration_key, last_fire_mark, due_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (integration_key) DO UPDATE SET
                last_fire_mark = EXCLUDED.last_fire_mark,
                due_at = COALESCE(collector_state.due_at, EXCLUDED.due_at)
        """, (key, mark, mark if arm else None))
    if arm:
        row["due_at"] = mark


def _real_connection(connection):
    """The wrapper behind ``django.db.connection``.

    Call this on the dispatch thread. The test handle is a proxy, and reading
    that proxy on a cohort thread opens a second session. That session then
    waits on the clock lock the dispatch transaction already holds.
    """
    return connections[connection.alias]


def _borrow_dispatch_connection(connection):
    """Point this thread's Django alias at the dispatch connection.

    Cohort threads do not own that connection. ``transaction.atomic`` looks the
    alias up on the calling thread, so the start decision installs it for the
    critical section and removes it before the poll runs.
    """
    if threading.get_ident() == connection._thread_ident:
        return False
    connection.inc_thread_sharing()
    setattr(connections._connections, connection.alias, connection)
    return True


def _return_dispatch_connection(connection, borrowed):
    if not borrowed:
        return
    try:
        delattr(connections._connections, connection.alias)
    except AttributeError:
        pass
    connection.dec_thread_sharing()


def _prepare_start(ctx, mark):
    """Stage the start under keeper locks owned by the enclosing transaction."""
    connection = ctx["connection"]
    row = ctx["row"]
    key = row["key"]
    borrowed = _borrow_dispatch_connection(connection)
    try:
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                # Another member of this cohort may already own the clock
                # lock. Do not wait for a sidecar holding this row and waiting
                # for that clock.
                _lock_row(cursor, key, nowait=True)
                _clock_lock(cursor)
                cursor.execute(LOAD_ONE, (key,))
                raw = cursor.fetchone()
                if raw is None or not raw[1]:
                    transaction.set_rollback(True, using=connection.alias)
                    return None
                current = _integration(raw)
                current["beat"] = read_beat(cursor)
                current["partial"] = _row_partial(current)
            if not _same_row(current, row):
                transaction.set_rollback(True, using=connection.alias)
                return None
            run_id = _insert_run(connection, key, ctx["started"])
            _record_mark(connection, current.copy(), key, mark)
        ctx["run_id"] = run_id
        ctx["before_start"] = current
        return current
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "55P03":
            raise
        return None
    finally:
        _return_dispatch_connection(connection, borrowed)


@contextmanager
def _poll_connection(ctx):
    """Keep QuickBooks token rotation independently committed during a dispatch."""
    connection = ctx["connection"]
    if ctx["row"]["key"] != "quickbooks" or ctx["caller_atomic"]:
        yield connection
        return
    # The caller's transaction owns the scheduler locks. Token refresh must
    # still commit before QuickBooks reads the data API.
    poll_connection = connection.copy(alias="collector_qbo_poll")
    connections[poll_connection.alias] = poll_connection
    try:
        yield poll_connection
    finally:
        try:
            poll_connection.close()
        finally:
            del connections[poll_connection.alias]


def _read_poll(ctx):
    """Bind the callable and complete the provisional database writes first."""
    try:
        with _poll_connection(ctx) as poll_connection:
            invoke = _bound_poll(ctx, poll_connection)
            mark = ctx["row"].get("mark") or ctx["now"]
            with _CONNECTION_GATE:
                current = _prepare_start(ctx, mark)
                if current is None:
                    return _HELD, None, None
                if current["key"] == "quickbooks" and poll_connection is ctx["connection"]:
                    return _invoke_poll(ctx, invoke, current, mark)
            return _invoke_poll(ctx, invoke, current, mark)
    except Exception as exc:
        if ctx.get("invoked"):
            return None, exc, ctx["started"]
        if ctx["log"]:
            ctx["log"](f"collector {ctx['row']['key']} failed {type(exc).__name__}")
        return _HELD, None, None


def _invoke_poll(ctx, invoke, current, mark):
    """Check and call together while the transaction still holds the keeper locks."""
    wall = ctx["wall"]
    moment = _as_utc(wall()) if wall is not None else _as_utc(ctx["started"])
    floor = current["due_at"] if _server_wait(current) else None
    yes, _, current_mark = _consult(current, moment)
    within_window = abs((moment - _as_utc(mark)).total_seconds()) <= TOLERANCE
    if yes and current_mark == mark and within_window and (floor is None or moment >= _as_utc(floor)):
        ctx["started"] = moment
        ctx["invoked"] = True
        try:
            outcome = invoke()
        except Exception as exc:
            return None, exc, _closed(moment, wall)
        return outcome, None, _closed(moment, wall)
    if _on_auto_mark(current, mark) and moment > _as_utc(mark) + timedelta(seconds=TOLERANCE):
        return _MISSED_ENTRY, None, moment
    return _HELD, None, None


def _settle_start(ctx, read):
    """Discard a refused provisional start before releasing the keeper locks."""
    run_id = ctx.get("run_id")
    if run_id is None:
        return
    row = ctx["row"]
    mark = row.get("mark") or ctx["now"]
    if read[0] is not _MISSED_ENTRY and read[0] is not _HELD:
        _stamp_start(ctx)
        if row["due_at"] is None and _on_auto_mark(row, mark):
            row["due_at"] = mark
        return
    connection = ctx["connection"]
    current = ctx["before_start"]
    _drop_run(connection, run_id)
    with connection.cursor() as cursor:
        if current["has_state"]:
            cursor.execute("""
                UPDATE public.collector_state SET last_fire_mark = %s, due_at = %s
                WHERE integration_key = %s
            """, (current["last_fire_mark"], current["due_at"], row["key"]))
        else:
            cursor.execute("DELETE FROM public.collector_state WHERE integration_key = %s", (row["key"],))
    if read[0] is _MISSED_ENTRY:
        _arm_refused(connection, row, read[2])


def _arm_refused(connection, row, moment):
    """The accepted mark was left before the call. A first poll stores the next boundary.

    An enable that never received a yes does not come through here, so it still
    stores nothing. A row that already has a deadline is moved by the missed-auto
    pass, which sees the same clock.
    """
    if row.get("due_at") is not None:
        return
    if (row.get("cadence_mode") or "auto") == "manual" or row.get("partial"):
        return
    mark = row.get("mark")
    if mark is None or not _on_auto_mark(row, mark):
        return
    beat = int(row.get("beat") or 300)
    moment = _as_utc(moment)
    nxt = snap_up(moment, beat)
    if nxt <= _as_utc(mark).replace(microsecond=0):
        nxt = next_auto_due(mark, beat, beat)
    key = row["key"]
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            _lock_row(cursor, key)
            _clock_lock(cursor)
            cursor.execute("""
                INSERT INTO public.collector_state (integration_key, due_at)
                VALUES (%s, %s)
                ON CONFLICT (integration_key) DO UPDATE SET due_at = EXCLUDED.due_at
                WHERE collector_state.due_at IS NULL
            """, (key, nxt))
    row["due_at"] = nxt


def _bound_poll(ctx, poll_connection):
    """The poll callable with its signature already applied.

    Building this is preparation. Calling it does not inspect or filter again.
    The start decision in ``_invoke_poll`` is the last step before the poll runs.
    """
    row = ctx["row"]
    kwargs = {
        "now": ctx["now"],
        "timeout": ctx["timeout"],
        "state_cursor": row["cursor"],
        "http": ctx["http"],
        "sleep": ctx["sleep"],
        "prober": ctx["prober"],
        "target_scope": row["target_scope"],
    }
    if row["key"] == "quickbooks":
        kwargs["connection"] = poll_connection
    if row["key"] == "analytics":
        kwargs["allow_legacy_path"] = False
    poll = ctx["poller"].poll
    accepted = inspect.signature(poll).parameters
    if not any(item.kind == inspect.Parameter.VAR_KEYWORD for item in accepted.values()):
        kwargs = {key: value for key, value in kwargs.items() if key in accepted}
    credentials = ctx["credentials"]
    settings = row["settings"]

    def invoke():
        return poll(credentials, settings, **kwargs)

    return invoke


def _stamp_start(ctx):
    """Store this entry's invocation. The insert may have used an earlier placeholder."""
    started = ctx.get("started")
    run_id = ctx.get("run_id")
    if started is None or run_id is None:
        return
    with ctx["connection"].cursor() as cursor:
        cursor.execute(
            "UPDATE public.collector_run SET started_at = %s WHERE id = %s",
            (started, run_id),
        )


def _close_poll(ctx, outcome, exc, finished):
    connection = ctx["connection"]
    row = ctx["row"]
    key = row["key"]
    now = ctx["now"]
    log = ctx["log"]
    completed = ctx["completed"]
    run_id = ctx["run_id"]
    if isinstance(exc, NotConfigured):
        _finish(connection, row, run_id, now, completed=completed, finished=finished,
                outcome="skipped", error_class=None,
                failures=row["failures"], success_at=None, store_success=False, cursor_value=None,
                store_cursor=False, store_error=False)
        if log:
            log(f"collector {key} skipped")
        return
    if isinstance(exc, PollError):
        _fail(connection, row, run_id, now, exc, log, completed=completed, finished=finished)
        return
    if exc is not None:
        _fail(connection, row, run_id, now, PollError(type(exc).__name__), log, completed=completed,
              finished=finished)
        return
    if not isinstance(outcome, Outcome):
        outcome = Outcome(outcome)
    # Configured credentials and tokens issued during the poll share one guard.
    row["secrets"] = _secrets(ctx["credentials"], outcome.secrets)
    failed = bool(outcome.failed)
    error_class = outcome.error_class if failed else None
    try:
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                complete_datasets = getattr(outcome, "complete_datasets", ())
                if outcome.records or complete_datasets:
                    staged = stage_records(
                        cursor, row, outcome.records, now,
                        complete=(not failed and not getattr(outcome, "partial", False)
                                  and getattr(outcome, "resume_after", None) is None),
                        complete_datasets=complete_datasets,
                        present_sources=getattr(outcome, "present_sources", None),
                    )
                else:
                    staged = 0
                _finish_cursor(
                    cursor, row, run_id, now,
                    outcome="failed" if failed else "settled",
                    error_class=error_class,
                    failures=row["failures"] + 1 if failed else 0,
                    success_at=None if failed else now,
                    store_success=not failed,
                    cursor_value=outcome.cursor,
                    store_cursor=not failed and outcome.cursor is not None,
                    store_error=True,
                    # Failed polls still append history. Only a settled run records what it staged.
                    staged_observations=staged if not failed and isinstance(staged, int) else None,
                    retry_after=throttle_after(error_class, getattr(outcome, "retry_after", None)) if failed else None,
                    resume_after=None if failed else getattr(outcome, "resume_after", None),
                    rate_limit=getattr(outcome, "rate_limit", None),
                    completed=completed,
                    finished=finished,
                )
    except Exception as settle_exc:
        _finish(
            connection, row, run_id, now, completed=completed, finished=finished, outcome="failed",
            error_class=type(settle_exc).__name__, failures=row["failures"] + 1, success_at=None,
            store_success=False, cursor_value=None, store_cursor=False, store_error=True,
        )
        if log:
            log(f"collector {key} failed {type(settle_exc).__name__}")
        return
    if log:
        log(f"collector {key} {'failed ' + error_class if failed and error_class else 'failed' if failed else 'settled'}")


def _fail(connection, row, run_id, now, exc, log, *, completed=None, finished=None):
    record = Record("_attempt", "poll", state="failed", error_class=exc.error_class)
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            stage_records(cursor, row, [record], now)
            _finish_cursor(
                cursor, row, run_id, now, outcome="failed", error_class=exc.error_class,
                failures=row["failures"] + 1, success_at=None, store_success=False,
                cursor_value=None, store_cursor=False, store_error=True,
                retry_after=throttle_after(exc.error_class, exc.retry_after),
                rate_limit=getattr(exc, "rate_limit", None),
                completed=completed, finished=finished,
            )
    if log:
        log(f"collector {row['key']} failed {exc.error_class}")


def _finish(connection, row, run_id, now, *, completed=None, finished=None, **fields):
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            _finish_cursor(cursor, row, run_id, now, completed=completed, finished=finished, **fields)


def _tune_cadence(cursor, row, *, settled):
    """Apply the Ditto hold band to a complete capture."""
    beat = row["beat"]
    mode = row["cadence_mode"]
    cadence = effective_cadence(mode, row["cadence"], row["aligned_beat"], beat)
    dittos = row["consecutive_dittos"]
    if mode != "auto" or not settled or "ditto_capture" not in row:
        return cadence, dittos

    if row["ditto_capture"]:
        dittos = min(dittos + 1, 3)
        direction = int(dittos >= 3)
    else:
        direction = -1 if dittos == 0 else 0
        dittos = 0

    if direction:
        seconds, aligned = step_cadence(mode, row["cadence"], row["aligned_beat"], beat, direction)
        if seconds != cadence:
            cursor.execute("""
                UPDATE public.collector_integration
                SET cadence_seconds = %s, aligned_beat_seconds = %s
                WHERE integration_key = %s
            """, (seconds, aligned, row["key"]))
            cadence = seconds
    return cadence, dittos


def _finish_cursor(cursor, row, run_id, now, *, outcome, error_class, failures, success_at, store_success, cursor_value, store_cursor, store_error, staged_observations=None, retry_after=None, resume_after=None, rate_limit=None, completed=None, finished=None):
    # Row lock first, then the clock lock: the sidecar holds the integration row
    # before it rebases. The reload replaces the clock this poll started with.
    _lock_row(cursor, row["key"])
    _clock_lock(cursor)
    _reload_clock(cursor, row)
    secrets = row.get("secrets") or []
    streak = int(row.get("throttle_streak") or 0)
    beat = int(row.get("beat") or 300)
    # The streak counts handled throttles. It does not multiply the wait, and a pre-policy
    # failure count does not move this due time. A continuation wait is not a streak.
    waiting_for_reset = resume_after is not None and resume_after > 0
    cadence, dittos = _tune_cadence(cursor, row, settled=outcome == "settled" and not waiting_for_reset)
    manual = (row.get("cadence_mode") or "auto") == "manual"
    if retry_after is not None:
        anchor = _recorded_at(now, completed)
        next_streak = streak + 1
        due = floor_due(anchor, cadence, math.ceil(retry_after), beat)
    elif waiting_for_reset:
        anchor = _recorded_at(now, completed)
        next_streak = 0
        due = floor_due(anchor, cadence, math.ceil(resume_after), beat)
    else:
        anchor = now
        next_streak = 0
        # A late wake keeps a manual pin's phase. Counting from the wake would stretch a 90s pin.
        due = _manual_due(row.get("due_at"), anchor, cadence) if manual else next_auto_due(anchor, cadence, beat)
    stored_limit, store_rate = _stored_rate_limit(rate_limit, secrets)
    if error_class:
        error_class = guard_text(error_class, secrets) or "redacted"
    if store_cursor:
        cursor_value = guard(cursor_value, secrets)
    if staged_observations is not None and (not isinstance(staged_observations, int) or staged_observations < 0):
        staged_observations = None
    cursor.execute(
        "UPDATE public.collector_run SET finished_at = %s, outcome = %s, error_class = %s, staged_observations = %s WHERE id = %s",
        (now if finished is None else finished, outcome, error_class, staged_observations, run_id),
    )
    cursor.execute("""
        INSERT INTO public.collector_state
            (integration_key, due_at, cursor, last_success_at, consecutive_failures, last_error_class,
             throttle_streak, resolved_credential_names, rate_limit, waiting_for_reset, consecutive_dittos)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (integration_key) DO UPDATE SET
            due_at = EXCLUDED.due_at,
            cursor = CASE WHEN %s THEN EXCLUDED.cursor ELSE collector_state.cursor END,
            last_success_at = CASE WHEN %s THEN EXCLUDED.last_success_at ELSE collector_state.last_success_at END,
            consecutive_failures = EXCLUDED.consecutive_failures,
            last_error_class = CASE WHEN %s THEN EXCLUDED.last_error_class ELSE collector_state.last_error_class END,
            throttle_streak = EXCLUDED.throttle_streak,
            waiting_for_reset = EXCLUDED.waiting_for_reset,
            consecutive_dittos = EXCLUDED.consecutive_dittos,
            resolved_credential_names = COALESCE(EXCLUDED.resolved_credential_names, collector_state.resolved_credential_names),
            rate_limit = CASE WHEN %s THEN EXCLUDED.rate_limit ELSE collector_state.rate_limit END
    """, (
        row["key"], due, Jsonb(cursor_value) if cursor_value is not None else None, success_at, failures, error_class,
        next_streak, row.get("resolved_credential_names"), Jsonb(stored_limit) if store_rate else None,
        waiting_for_reset, dittos, store_cursor, store_success, store_error, store_rate,
    ))


def _manual_due(previous, anchor, cadence):
    """The next pin after ``anchor``, counted from the deadline that was scheduled.

    The first poll has no deadline and starts the pin from ``anchor``. A later poll
    steps from that deadline, including when the worker reached it late.
    """
    step = timedelta(seconds=int(cadence))
    if previous is None:
        return anchor + step
    due = _as_utc(previous) + step
    while due <= anchor:
        due += step
    return due


def _stored_rate_limit(rate_limit, secrets):
    """The header snapshot, or nothing when this poll did not report one."""
    if not isinstance(rate_limit, dict):
        return None, False
    return guard(rate_limit, secrets), True
