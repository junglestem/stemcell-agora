"""Schedule ``collector_integration`` rows from one collector dispatch.

A row is eligible when it is enabled. The keeper, not a missing ``due_at``, decides whether it fires. The
deployment beat (default 300s) is the grid. An automatic cadence is a rung on that grid
(300s, 600s, 900s, 3000s at the default). A deadline left by the previous scheduler is put
on the beat before that choice. An ordinary one moves to the nearest boundary. An active
server wait snaps forward and is not shortened. A partial retry stays off the grid. The
dispatcher resolves credentials for a future boundary before the wait, then starts that
poll on the beat. Integrations that share the boundary are started together, so one slow
read does not move the next start off the beat. Each member is guarded when it is
invoked. One that has left the second is deferred on its own; the others still run.
The poller's clock is the keeper's mark. A load that leaves that mark's
five-second window defers those automatic rows to the next beat. The run records
that member's invocation and the time the poll returned. Enabling, waking, or
reconfiguring a row does not store its first deadline. The keeper is asked at
selection. No deadline, and an ask outside the mark's window, means no call. A manual
pin is the owner's seconds and can be shorter than the beat. A disabled row is not an
attempt. One integration's failure does not stop the others. ``target_scope`` is the
upstream account, site, or project the row may publish. Square and UniFi Home stage every
site the credential returns. Every other integration drops a row outside that binding before
visibility is assigned. Tokens and session cookies issued during the poll join the configured
credentials in the persistence guard.

A 429 waits. ``due_at`` is the first beat at or after the server's ``Retry-After`` or
``RateLimit-Reset``, counted from when that failure is recorded. Auto also steps one rung
away from the beat, and that rung is what the next ordinary poll uses. It does not stretch
a shorter server wait. The streak still counts throttles this policy has deferred, and it
does not multiply the wait. Failures already on the row do not lengthen the first wait.
Time already spent in the poll does not come out of the server's hint. A settled poll can
still set ``resume_after`` when it stopped at the window: the next due is the first beat
at or after that wait, and the streak stays clear. The cadence rung does not move for a
continuation. The rows it read are staged, and the cursor keeps the rest.
``rate_limit_per_minute``, when set, is the minimum gap between requests inside the cycle.
The last response's RateLimit snapshot is stored on the state row for Health & Events.
Requests inside one poll stay serial. ``concurrency_limit`` is a ceiling the poll already
meets by doing one request at a time; it is not a fan-out. Integrations that share a
boundary overlap so each of them is invoked on that beat. The guard for that beat is
the clock read at the call, after the poll's signature and arguments are ready.
That read stamps the run, and the poll call is the next step. A member whose call
has left the mark's five-second window waits for the next one. A member the keeper
did not accept never reaches that call.

A settled run whose coverage is only partial is a different wait. The row is pulled
forward by one collector wake, up to a fixed bound, and then left on its cadence.
That retry polls the integration the same way the cadence does. It does not shorten
the rate-limit wait and it does not narrow the datasets the poller fetches. That early
due is not snapped onto the beat.
"""
import inspect
import json
import math
import threading
from datetime import datetime, timedelta, timezone

from django.db import transaction
from psycopg.types.json import Jsonb

from apps.commondata.capture_health import refresh_capture_stats
from apps.commondata.collector import vault
from apps.commondata.collector.health import reconcile_integration_health
from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.heartbeat import (
    TOLERANCE, ask, effective_cadence, floor_due, nearest_beat, next_auto_due, read_beat,
    rung_index, snap_down, snap_up, step_cadence,
)
from apps.commondata.collector.http import Http
from apps.commondata.collector.pollers.qbo_auth import CLIENT_ENV, KEY_ENV
from apps.commondata.collector.project import guard, guard_text, secret_values
from apps.commondata.collector.stage import Outcome, Record, stage_records

# Serializes a deadline rebase with a poll that is finishing. Dispatch's overlap
# lock is 118102 and is taken first; this one is taken while that row lock is held.
CLOCK_LOCK = 118103

LOAD = """
    SELECT i.integration_key, i.enabled, i.cadence_seconds, i.timeout_seconds, i.credential_env, i.settings,
           i.org_node_id::text, i.rbac_domain, i.public, i.target_scope, i.rate_limit_per_minute,
           s.due_at, s.cursor, s.consecutive_failures, s.throttle_streak,
           i.cadence_mode, i.aligned_beat_seconds,
           coalesce(s.partial_retries, 0), coalesce(s.waiting_for_reset, false)
    FROM public.collector_integration i
    LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
    ORDER BY i.integration_key
"""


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
    wait: auto back-off is one rung of the beat ladder, applied by the scheduler before this
    floor is snapped onto the beat. A pre-policy failure count is not an input.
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


def _lock_row(cursor, key):
    """The integration row, before the clock lock. The sidecar already holds this lock."""
    cursor.execute(
        "SELECT cadence_seconds FROM public.collector_integration WHERE integration_key = %s FOR UPDATE",
        (key,),
    )


def _reload_clock(cursor, row):
    """The cadence and beat committed before this finish.

    The owner can save a pin or the beat while this poll is on the network. The
    in-memory row is the clock from when the poll started.
    """
    cursor.execute(
        """
        SELECT COALESCE(cadence_mode, 'auto'), cadence_seconds, aligned_beat_seconds
        FROM public.collector_integration
        WHERE integration_key = %s
        """,
        (row["key"],),
    )
    mode, cadence, aligned = cursor.fetchone()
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


_SPENT = set()


def clear_spent():
    """Forget yeses from an earlier wake. One wake spends each mark once."""
    _SPENT.clear()


def spend(key, mark):
    """Record that this mark's yes has been used."""
    if mark is None:
        return
    _SPENT.add((key, _as_utc(mark).replace(microsecond=0)))


def was_spent(key, mark):
    """True when this wake already accepted ``mark`` for ``key``."""
    if mark is None:
        return False
    return (key, _as_utc(mark).replace(microsecond=0)) in _SPENT


def _outside_mark(mark, wall):
    """True when the wall clock is more than five seconds from the scheduled mark."""
    if wall is None or mark is None:
        return False
    return abs((_as_utc(wall()) - _as_utc(mark)).total_seconds()) > TOLERANCE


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


def cycle(connection, *, now, environ, registry, transport=None, sleep=None, prober=None, log=None, clock=None, completed=None, wall=None, warmed=None, keep_spent=False):
    """Poll every integration the keeper accepts. Returns whether any was selected.

    ``now`` is the ask. The wall clock is the guard and is not a second ask.
    The poller's clock is the keeper's mark. Automatic rows that share a mark
    are started together on it. The load can leave that mark's five-second
    window. Those rows are then deferred to the next beat instead of being
    started on the later read. A slow
    poll does not move the next of those starts off the mark. Each entry prepares
    its call, then reads the clock. Only an entry that has left the window is
    deferred, and that read is the last step before the call. A manual pin and a
    partial retry start after them, at their own mark. ``warmed`` is credentials
    already resolved for this wake.
    """
    if not keep_spent:
        clear_spent()
    # The ask is the moment the worker brought to this call. Reading the wall
    # clock here would let the load itself move the decision. The guard later
    # in the attempt is the clock that can refuse the call.
    ask_at = _as_utc(now)
    with connection.cursor() as cursor:
        cursor.execute(LOAD)
        rows = cursor.fetchall()
        beat = read_beat(cursor)
    due = []
    for raw in rows:
        if len(raw) < 2 or not raw[1]:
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
        left = bool(cohort) and _outside_mark(mark, wall)
        shared = len(cohort) >= 2 and not left
        if left:
            missed = True
            # The load left the window before any member was opened. A first
            # poll still has no deadline; store the next boundary here. A row
            # that already had one is moved by the missed-auto pass below.
            for row in cohort:
                _arm_refused(connection, row, wall() if wall is not None else ask_at)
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
        pending = rest if shared or left else cohort + rest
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


def _consult(row, moment):
    """The keeper's answer for this row. A stored due that was already spent is not a second yes."""
    beat = int(row.get("beat") or 300)
    mode = row.get("cadence_mode") or "auto"
    seconds = effective_cadence(mode, row.get("cadence"), row.get("aligned_beat"), beat)
    due = None if row.get("due_at") is None else _as_utc(row["due_at"])
    yes, gap, mark = ask(
        moment, beat, due=due, mode=mode, cadence=seconds, partial=bool(row.get("partial")), spent=False,
    )
    if yes and due is not None and was_spent(row["key"], mark):
        yes, gap, mark = ask(
            moment, beat, due=due, mode=mode, cadence=seconds, partial=bool(row.get("partial")), spent=True,
        )
    return yes, gap, mark


def _secrets(credentials, runtime):
    """Environment values plus credentials issued inside the poll. Order does not matter; blanks are dropped."""
    values = secret_values(credentials)
    for value in runtime or []:
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return list(dict.fromkeys(values))


def _attempt(connection, row, *, now, environ, registry, transport, sleep, prober, log, clock, completed, wall=None, warmed=None, started=None):
    spend(row["key"], row.get("mark") or now)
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
    """The mark's window closed before the call. The poll was not called."""


_MISSED_ENTRY = _MissedEntry()
_HELD = _HeldPoll()


def _attempt_together(connection, rows, **kwargs):
    """Start every poll still on the cut, then record each result.

    QuickBooks keeps the caller's connection. The other reads overlap. Each entry
    reads the clock and starts, or is deferred, as one step. A member that misses
    the cut does not cancel a member that is still on it. Each run stores its own
    invocation. Recording stays on this thread, in key order.
    """
    log = kwargs.get("log")
    wall = kwargs.get("wall")
    now = kwargs["now"]
    if _outside_mark(now, wall):
        return "missed"
    prepared = []
    missed_keys = []
    for row in rows:
        spend(row["key"], row.get("mark") or now)
        try:
            ctx = _open_poll(connection, row, **kwargs)
        except Exception as exc:
            if log:
                log(f"collector {row['key']} failed {type(exc).__name__}")
            continue
        if ctx == "missed":
            missed_keys.append(row["key"])
            continue
        if ctx is not None:
            prepared.append(ctx)
    if _outside_mark(now, wall):
        for ctx in prepared:
            _drop_run(connection, ctx["run_id"])
            missed_keys.append(ctx["row"]["key"])
        prepared = []
    results = {}
    threads = []
    on_connection = []
    for ctx in prepared:
        if ctx["row"]["key"] == "quickbooks":
            on_connection.append(ctx)
            continue
        thread = threading.Thread(
            target=_stash_read, args=(ctx, results), name=f"collector-{ctx['row']['key']}",
        )
        thread.start()
        threads.append(thread)
    for ctx in on_connection:
        _stash_read(ctx, results)
    for thread in threads:
        thread.join()
    ran = False
    for ctx in prepared:
        key = ctx["row"]["key"]
        read = results.get(key)
        if read is None:
            read = (None, RuntimeError("collector poll did not return"), _closed(ctx["started"], ctx["wall"]))
        if _entry_missed(ctx, read):
            missed_keys.append(key)
            continue
        if read[0] is _HELD:
            _drop_run(connection, ctx["run_id"])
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


def _entry_missed(ctx, read):
    """Drop a run whose invocation missed the cut. ``True`` when nothing was called."""
    if read[0] is not _MISSED_ENTRY:
        return False
    _drop_run(ctx["connection"], ctx["run_id"])
    return True


def _finish_entry(ctx):
    """Invoke one prepared poll on this thread. ``"missed"`` means that entry was deferred."""
    try:
        read = _read_poll(ctx)
    except Exception as exc:
        log = ctx["log"]
        if log:
            log(f"collector {ctx['row']['key']} failed {type(exc).__name__}")
        return None
    if _entry_missed(ctx, read):
        return "missed"
    if read[0] is _HELD:
        _drop_run(ctx["connection"], ctx["run_id"])
        return None
    try:
        _close_poll(ctx, *read)
    except Exception as exc:
        log = ctx["log"]
        if log:
            log(f"collector {ctx['row']['key']} failed {type(exc).__name__}")
    return None


def _stash_read(ctx, results):
    try:
        results[ctx["row"]["key"]] = _read_poll(ctx)
    except Exception as exc:
        results[ctx["row"]["key"]] = (None, exc, _closed(ctx["started"], ctx["wall"]))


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
            SELECT i.integration_key, i.credential_env, s.due_at
            FROM public.collector_integration i
            JOIN public.collector_state s ON s.integration_key = i.integration_key
            WHERE i.enabled
              AND coalesce(i.cadence_mode, 'auto') <> 'manual'
              AND coalesce(s.partial_retries, 0) = 0
              AND s.due_at IS NOT NULL
            ORDER BY i.integration_key
        """)
        due = [
            (key, list(names or []))
            for key, names, at in cursor.fetchall()
            if _as_utc(at).replace(microsecond=0) == target
        ]
    for key, names in due:
        _cached_credentials(connection, {"key": key, "credential_env": names}, environ, warmed)


def _cached_credentials(connection, row, environ, warmed):
    """``(kind, payload)`` for this integration. ``warmed`` remembers the pair for the wake."""
    key = row["key"]
    if warmed is not None and key in warmed:
        return warmed[key]
    names = (*CLIENT_ENV, KEY_ENV) if key == "quickbooks" else row["credential_env"]
    try:
        result = ("ok", vault.resolve(connection, key, names, environ))
    except NotConfigured as exc:
        result = ("not_configured", exc)
    except PollError as exc:
        result = ("poll_error", exc)
    except Exception as exc:
        result = ("error", PollError(type(exc).__name__))
    if warmed is not None:
        warmed[key] = result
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
    """Resolve credentials, then insert the run. ``None`` means it was already recorded.

    ``"missed"`` means the boundary's second was left before the poll. Nothing is
    inserted in that case, or the inserted run is removed. ``now`` stays the
    scheduled cut. ``started`` is replaced with this entry's invocation when the
    poll is called.
    """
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
            if _on_auto_mark(row, row.get("mark") or now) and _outside_mark(row.get("mark") or now, wall):
                _arm_refused(connection, row, wall() if wall is not None else now)
                return "missed"
            credentials = payload
        else:
            cred_error = (kind, payload)
    if started is None:
        started = _as_utc(wall()) if wall is not None else _as_utc(now)
    run_id = _insert_run(connection, key, started)
    if (
        poller is not None and cred_error is None
        and _on_auto_mark(row, row.get("mark") or now) and _outside_mark(row.get("mark") or now, wall)
    ):
        _drop_run(connection, run_id)
        _arm_refused(connection, row, wall() if wall is not None else now)
        return "missed"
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
        "connection": connection, "row": row, "now": now, "started": started, "wall": wall, "log": log,
        "clock": clock, "completed": completed, "run_id": run_id, "poller": poller,
        "credentials": credentials, "http": http, "timeout": timeout, "sleep": sleep,
        "prober": prober,
    }
    # On the dispatch thread, before an overlapping read starts. The worker must
    # not take the clock lock: this transaction already holds it in tests, and
    # the read would wait for itself. The guard in ``_read_poll`` is still the
    # last clock read before the call.
    _store_open_mark(ctx)
    return ctx


def _read_poll(ctx):
    """Invoke this entry. Preparation finishes before the mark is read.

    Signature inspection and argument filtering bind the call first. The open
    mark was stored on the dispatch thread before this read. The clock read
    here is the guard and this run's start. The poll is the next step. A member
    that has left the mark's five-second window returns ``_MISSED_ENTRY`` and
    the poller is not called. The finish time is read after the poll returns.
    """
    invoke = _bound_poll(ctx)
    row = ctx["row"]
    wall = ctx["wall"]
    mark = row.get("mark") or ctx["now"]
    moment = _as_utc(wall()) if wall is not None else _as_utc(ctx["started"])
    if _outside_mark(mark, wall):
        if _on_auto_mark(row, mark):
            return _MISSED_ENTRY, None, None
        return _HELD, None, None
    ctx["started"] = moment
    try:
        outcome = invoke()
    except Exception as exc:
        return None, exc, _closed(moment, wall)
    return outcome, None, _closed(moment, wall)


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


def _store_open_mark(ctx):
    """Store the mark an automatic row is about to fire when it has no deadline yet.

    This is the beat the keeper accepted, not a deadline computed at enable time.
    The write finishes before the guard reads the clock.
    """
    row = ctx["row"]
    if row.get("due_at") is not None:
        return
    if (row.get("cadence_mode") or "auto") == "manual" or row.get("partial"):
        return
    mark = row.get("mark")
    if mark is None:
        return
    mark = _as_utc(mark).replace(microsecond=0)
    key = row["key"]
    connection = ctx["connection"]
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            _lock_row(cursor, key)
            _clock_lock(cursor)
            cursor.execute("""
                INSERT INTO public.collector_state (integration_key, due_at)
                VALUES (%s, %s)
                ON CONFLICT (integration_key) DO UPDATE SET due_at = EXCLUDED.due_at
                WHERE collector_state.due_at IS NULL
            """, (key, mark))
            cursor.execute(
                "SELECT due_at FROM public.collector_state WHERE integration_key = %s",
                (key,),
            )
            stored = cursor.fetchone()
    if stored is not None and stored[0] is not None:
        row["due_at"] = _as_utc(stored[0])


def _bound_poll(ctx):
    """The poll callable with its signature already applied.

    Building this is preparation. Calling it does not inspect or filter again,
    so the guard in ``_read_poll`` is the last step before the poll runs.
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
        kwargs["connection"] = ctx["connection"]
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
    _stamp_start(ctx)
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
                    row["admitted_observations"] = 0
                    row["content_changed"] = False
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
                    reported=len(outcome.records) if outcome.records else 0,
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


def _cadence_direction(outcome, reported, staged, retry_after, resume_after, admitted=0, content_changed=False):
    """+1 backs off, -1 returns toward the beat, 0 leaves the rung.

    A throttle steps out. A settled poll whose content changed steps back.
    A snapshot whose payload matches the one already stored is low observed
    change, including when the new poll time inserts another row. Inserted
    rows are not the signal. An empty capture steps out. A nonempty capture
    whose admitted observations were already stored steps out too. Rows the
    scope dropped, a continuation wait, a skip, and an ordinary failure do not
    move the rung.
    """
    del staged
    if retry_after is not None:
        return 1
    if outcome != "settled" or (resume_after is not None and resume_after > 0):
        return 0
    if content_changed:
        return -1
    if not reported or admitted:
        return 1
    return 0


def _tune_cadence(cursor, row, *, outcome, reported, staged, retry_after, resume_after):
    """Effective seconds for this due time. Auto writes the row only when the rung changes."""
    beat = int(row.get("beat") or 300)
    mode = row.get("cadence_mode") or "auto"
    if mode == "auto":
        direction = _cadence_direction(
            outcome, reported, staged, retry_after, resume_after,
            admitted=row.get("admitted_observations") or 0,
            content_changed=row.get("content_changed", False),
        )
        if direction:
            old_index = rung_index(row["cadence"], row["aligned_beat"])
            new_seconds, new_aligned = step_cadence(
                mode, row["cadence"], row["aligned_beat"], beat, direction,
            )
            if rung_index(new_seconds, new_aligned) != old_index:
                cursor.execute("""
                    UPDATE public.collector_integration
                    SET cadence_seconds = %s, aligned_beat_seconds = %s
                    WHERE integration_key = %s AND cadence_mode = 'auto'
                """, (new_seconds, new_aligned, row["key"]))
                if cursor.rowcount:
                    row["cadence"] = new_seconds
                    row["aligned_beat"] = new_aligned
    return effective_cadence(mode, row["cadence"], row["aligned_beat"], beat)


def _finish_cursor(cursor, row, run_id, now, *, outcome, error_class, failures, success_at, store_success, cursor_value, store_cursor, store_error, staged_observations=None, reported=0, retry_after=None, resume_after=None, rate_limit=None, completed=None, finished=None):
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
    cadence = _tune_cadence(
        cursor, row, outcome=outcome, reported=reported, staged=staged_observations,
        retry_after=retry_after, resume_after=resume_after,
    )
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
             throttle_streak, resolved_credential_names, rate_limit, waiting_for_reset)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (integration_key) DO UPDATE SET
            due_at = EXCLUDED.due_at,
            cursor = CASE WHEN %s THEN EXCLUDED.cursor ELSE collector_state.cursor END,
            last_success_at = CASE WHEN %s THEN EXCLUDED.last_success_at ELSE collector_state.last_success_at END,
            consecutive_failures = EXCLUDED.consecutive_failures,
            last_error_class = CASE WHEN %s THEN EXCLUDED.last_error_class ELSE collector_state.last_error_class END,
            throttle_streak = EXCLUDED.throttle_streak,
            waiting_for_reset = EXCLUDED.waiting_for_reset,
            resolved_credential_names = COALESCE(EXCLUDED.resolved_credential_names, collector_state.resolved_credential_names),
            rate_limit = CASE WHEN %s THEN EXCLUDED.rate_limit ELSE collector_state.rate_limit END
    """, (
        row["key"], due, Jsonb(cursor_value) if cursor_value is not None else None, success_at, failures, error_class,
        next_streak, row.get("resolved_credential_names"), Jsonb(stored_limit) if store_rate else None,
        waiting_for_reset, store_cursor, store_success, store_error, store_rate,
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
