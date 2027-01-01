"""Schedule ``collector_integration`` rows from one collector dispatch.

Dispatch groups candidates for the keeper's mark. Each poll rechecks the current
row after credential resolution. Ordinary marks have a five-second window.
The invocation guard also enforces any server floor. Manual pins and coverage
retries use their own deadlines.

A settled poll keeps its cadence. With failure backoff on, a failure waits
cadence, then twice that, up to one day, and a Retry-After is the floor.
Backoff off keeps the next beat. A sweep continuation still waits out its
resume hint on the beat. Each poll records its real start and finish, and
stages data only in its configured intake scope. A spent request budget stages
what was already read and is not a failure.
"""
import inspect
import json
import logging
import math
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from queue import Empty, SimpleQueue
from time import monotonic

from django.db import OperationalError, connections, transaction
from django.utils.crypto import salted_hmac
from psycopg.errors import DeadlockDetected, LockNotAvailable
from psycopg.types.json import Jsonb

from apps.commondata.collector import vault
from apps.commondata.collector.bounded_stage import stage_spool
from apps.commondata.collector.budget import collecting_records, collecting_secrets, get_gate
from apps.commondata.collector.errors import BudgetExhausted, NotConfigured, PollError
from apps.commondata.collector.health import clear_settled_retry, reconcile_integration_health
from apps.commondata.collector.heartbeat import (
    DEFAULT_BEAT, MAX_SECONDS, TOLERANCE, ask, effective_cadence, floor_due, nearest_beat, next_auto_due,
    read_beat, read_max_threads, snap_down, snap_up,
)
from apps.commondata.collector.memory import settlement_memory
from apps.commondata.collector.http import Http
from apps.commondata.collector.pollers import DEFAULT_RUN_ORDER
from apps.commondata.collector.pollers.qbo_auth import CLIENT_ENV, INTEGRATION_KEYS, KEY_ENV
from apps.commondata.collector.project import guard, guard_text, secret_values
from apps.commondata.collector.spool import Spool, reap
from apps.commondata.collector.stage import Outcome, Record, stage_records

LOGGER = logging.getLogger("collector")

# Planning and deadline writes use short transactions. The row lock protects
# schedule changes, while a per-integration session lock protects the read and
# settlement after the mark commits.
DISPATCH_LOCK = 118102
CLOCK_LOCK = 118103
POLL_LOCK_NAMESPACE = 118104
HOUSEKEEP_LOCK = 118105
READ_LOCK_NAMESPACE = 118106

LOAD = """
    SELECT i.integration_key, i.enabled, i.cadence_seconds, i.timeout_seconds, i.credential_env, i.settings,
           i.org_node_id::text, i.rbac_domain, i.public, i.target_scope, i.rate_limit_per_minute,
           s.due_at, s.cursor, s.consecutive_failures,
           i.cadence_mode, i.aligned_beat_seconds,
           coalesce(s.partial_retries, 0), i.xmin::text,
           s.last_fire_mark, s.integration_key IS NOT NULL,
           i.request_budget, i.failure_backoff, i.capture_generation, i.capture_credential_digest
    FROM public.collector_integration i
    LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
"""
LOAD_ONE = LOAD + " WHERE i.integration_key = %s"


def _as_utc(moment):
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def running_integrations(cursor):
    """Integration keys reserved for dispatch, reading, or settlement."""
    cursor.execute("""
        SELECT i.integration_key
        FROM public.collector_integration i
        JOIN pg_locks l ON l.locktype = 'advisory' AND l.granted
          AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
          AND l.classid = %s AND l.objsubid = 2
          AND l.objid::bigint = (hashtext(i.integration_key)::bigint & 4294967295)
    """, (POLL_LOCK_NAMESPACE,))
    return {row[0] for row in cursor.fetchall()}


def _poll_lock(connection, key, *, release=False):
    return _integration_lock(connection, POLL_LOCK_NAMESPACE, key, release=release)


def _integration_lock(connection, namespace, key, *, release=False):
    with connection.cursor() as cursor:
        if release:
            cursor.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (namespace, key))
        else:
            cursor.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))", (namespace, key))
        return cursor.fetchone()[0]


def _take_read_slot(connection, key, limit):
    """Count and acquire read slots across dispatch sessions."""
    with _planning_lock(connection), connection.cursor() as cursor:
        cursor.execute("""
            SELECT count(*) FROM pg_locks
            WHERE locktype = 'advisory' AND granted AND objsubid = 2
              AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
              AND classid = %s
        """, (READ_LOCK_NAMESPACE,))
        occupied = cursor.fetchone()[0]
        if occupied >= limit:
            return None
        _integration_lock(connection, READ_LOCK_NAMESPACE, key)
        return occupied + 1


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
               i.failure_backoff
        FROM public.collector_integration i
        WHERE i.integration_key = %s
        """,
        (row["key"],),
    )
    mode, cadence, aligned, failure_backoff = cursor.fetchone()
    row["cadence_mode"] = mode
    row["cadence"] = int(cadence)
    row["aligned_beat"] = int(aligned)
    row["failure_backoff"] = bool(failure_backoff)
    row["beat"] = read_beat(cursor)


def _record_schedule(cursor, keys, moment):
    """Append the schedule now in effect. ``moment`` is when it takes effect."""
    from apps.commondata.collector.compression import record_live_schedule

    record_live_schedule(cursor, keys, moment)


def _schedule_in_effect(now, wall, completed):
    """When this schedule write lands. The row lock and the clock lock are already held.

    ``now`` is the poll's start. The return is earlier than this read: the worker
    can leave the poll, then wait on the shared gate and on these locks. A
    revision stamped at the return would govern a boundary the new deadline had
    not reached. The read is the moment the deadline takes effect.
    """
    if wall is not None:
        moment = _as_utc(wall())
    else:
        moment = _recorded_at(now, completed)
    started = _as_utc(now)
    return moment if moment >= started else started


def rebase_ordinary_deadlines(cursor, *, only_key=None, moment=None):
    """Move pending cadence deadlines onto the clock the owner just saved.

    A mark without a cadence anchor stays committed and can only snap forward.
    A partial retry that is already sooner than the new deadline stays too.
    ``only_key`` limits a cadence pin to one row. A beat change rebases all rows.
    ``moment`` is when the save landed. That save appends the schedule that
    takes effect then. A later save does not erase it, and a save after a
    boundary's window does not govern that boundary.

    The clock lock is held until the caller's transaction commits. A poll that
    finishes in that window waits, then schedules from the saved clock instead of
    writing the deadline it computed when it started.
    """
    _clock_lock(cursor)
    beat = read_beat(cursor)
    moment = _as_utc(moment or datetime.now(timezone.utc))
    cursor.execute("""
        SELECT i.integration_key, i.cadence_mode, i.cadence_seconds, i.aligned_beat_seconds,
               s.due_at, COALESCE(s.partial_retries, 0), s.cadence_anchor
        FROM public.collector_integration i
        JOIN public.collector_state s ON s.integration_key = i.integration_key
        WHERE s.due_at IS NOT NULL
          AND s.backoff_until IS NULL
          AND (%s::text IS NULL OR i.integration_key = %s)
    """, (only_key, only_key))
    rows = cursor.fetchall()
    for key, mode, cadence, aligned, due_at, partials, anchor in rows:
        seconds = effective_cadence(mode or "auto", cadence, aligned, beat)
        manual = (mode or "auto") == "manual"
        due_at = _as_utc(due_at)
        if anchor is None:
            new_due = due_at if manual or partials else snap_up(due_at, beat)
        else:
            anchor = _as_utc(anchor)
            new_due = anchor + timedelta(seconds=seconds) if manual else next_auto_due(anchor, seconds, beat)
            if partials and due_at <= new_due:
                continue
        if new_due != due_at:
            cursor.execute(
                "UPDATE public.collector_state SET due_at = %s WHERE integration_key = %s",
                (new_due, key),
            )
    _record_schedule(cursor, [key for key, *_rest in rows], moment)


def defer_missed_auto(connection, moment, only_keys=None):
    """Move a beat-aligned automatic deadline this wake has already missed.

    ``only_keys`` limits the move to those integrations. The other rows stay,
    including a cohort member that still made this cut.

    The next poll is the next boundary after ``moment``. A wake within five
    seconds of a boundary takes that cut, and this does not move it. A deadline
    still inside that window stays. A manual pin, a partial retry, and any other
    off-grid due stay where they are. A snapped server wait is on the beat, so
    one more than five seconds behind moves forward with the ordinary rows.
    Each write holds the integration row and then the clock lock, the same
    order as a poll finishing and as the sidecar rebase.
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
              AND s.backoff_until IS NULL
              AND coalesce(s.partial_retries, 0) = 0
        """, (moment,))
        deadlines = cursor.fetchall()
        running = running_integrations(cursor)
        missed = []
        for key, due in deadlines:
            if key in running:
                continue
            if only_keys is not None and key not in only_keys:
                continue
            due = _as_utc(due).replace(microsecond=0)
            if (moment - due).total_seconds() <= TOLERANCE:
                continue
            if snap_down(due, beat) == due:
                missed.append(key)
    for key in missed:
        with _planning_lock(connection), transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                if key in running_integrations(cursor):
                    continue
                _lock_row(cursor, key)
                _clock_lock(cursor)
                beat = read_beat(cursor)
                nxt = snap_up(moment, beat)
                cursor.execute("""
                    SELECT coalesce(i.cadence_mode, 'auto'), i.enabled, s.due_at,
                           coalesce(s.partial_retries, 0), s.backoff_until
                    FROM public.collector_integration i
                    JOIN public.collector_state s ON s.integration_key = i.integration_key
                    WHERE i.integration_key = %s
                """, (key,))
                row = cursor.fetchone()
                if row is None:
                    continue
                mode, enabled, due, partials, backoff_until = row
                if not enabled or mode == "manual" or partials or due is None or backoff_until is not None:
                    continue
                due = _as_utc(due).replace(microsecond=0)
                if (moment - due).total_seconds() <= TOLERANCE or snap_down(due, beat) != due:
                    continue
                cursor.execute(
                    """
                    UPDATE public.collector_state
                    SET due_at = %s
                    WHERE integration_key = %s
                    """,
                    (nxt, key),
                )
                _record_schedule(cursor, [key], moment)


def normalize_legacy_deadlines(connection, moment=None):
    """Put deadlines written before the beat onto it.

    An ordinary automatic deadline moves to the nearest boundary. A tie moves
    forward. A committed mark without a cadence anchor can only snap forward.
    A genuine partial retry stays off the grid. A manual pin is left alone.
    Disabled automatic rows are included, so a later enable is already on the beat.
    ``moment`` is the wake that noticed the old deadline. The moved deadline
    takes effect then, so it does not reclassify a boundary that already closed.
    """
    moment = _as_utc(moment or datetime.now(timezone.utc))
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
        cursor.execute("""
            SELECT i.integration_key, coalesce(i.cadence_mode, 'auto'),
                   s.due_at, s.cadence_anchor, coalesce(s.partial_retries, 0),
                   s.backoff_until
            FROM public.collector_integration i
            JOIN public.collector_state s ON s.integration_key = i.integration_key
            WHERE s.due_at IS NOT NULL
        """)
        pending = cursor.fetchall()
    for key, mode, due, anchor, partials, backoff_until in pending:
        if mode == "manual" or due is None or backoff_until is not None:
            continue
        target = _normalized_due(_as_utc(due), beat, anchor, partials)
        if target is None or target == _as_utc(due):
            continue
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                _lock_row(cursor, key)
                _clock_lock(cursor)
                beat = read_beat(cursor)
                cursor.execute("""
                    SELECT coalesce(i.cadence_mode, 'auto'), s.due_at,
                           s.cadence_anchor, coalesce(s.partial_retries, 0),
                           s.backoff_until
                    FROM public.collector_integration i
                    JOIN public.collector_state s ON s.integration_key = i.integration_key
                    WHERE i.integration_key = %s
                """, (key,))
                row = cursor.fetchone()
                if row is None:
                    continue
                mode, due, anchor, partials, backoff_until = row
                if mode == "manual" or due is None or backoff_until is not None:
                    continue
                due = _as_utc(due)
                target = _normalized_due(due, beat, anchor, partials)
                if target is None or target == due:
                    continue
                cursor.execute(
                    """
                    UPDATE public.collector_state
                    SET due_at = %s
                    WHERE integration_key = %s
                    """,
                    (target, key),
                )
                _record_schedule(cursor, [key], moment)


def _normalized_due(due, beat, anchor, partials):
    """The beat this stored deadline should use, or ``None`` to leave it."""
    if partials:
        return None
    if anchor is None:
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
    """Expire captured data and reconcile integration health without a poll."""
    # Multiple wakes can finish together. Serialize the shared
    # health-event writes without taking the planner's lock.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (HOUSEKEEP_LOCK,))
        if not cursor.fetchone()[0]:
            return
    try:
        try:
            with connection.cursor() as cursor:
                running = running_integrations(cursor)
            reconcile_integration_health(connection, now, running=running)
        except Exception:
            if not log:
                raise
            LOGGER.exception("collector health events failed")
        try:
            from apps.commondata.collector.retention import purge_captures

            purge_captures(connection, now)
            with connection.cursor() as cursor:
                reap(cursor, now, POLL_LOCK_NAMESPACE)
        except Exception:
            if not log:
                raise
            LOGGER.exception("collector capture purge failed")
        if os.environ.get("AGORA_PROCESS_ROLE") == "collector":
            try:
                from apps.commondata.collector.conformance import run as measure_conformance

                measure_conformance(connection, now)
            except Exception:
                if not log:
                    raise
                LOGGER.exception("collector declaration conformance failed")
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", (HOUSEKEEP_LOCK,))


def cycle(connection, *, now, environ, registry, transport=None, sleep=None, prober=None, log=None, clock=None, completed=None, wall=None, warmed=None, record_counts=None):
    """Poll every integration the keeper accepts. Returns whether any was selected.

    ``now`` is the ask. The wall clock is the guard and is not a second ask.
    The keeper selects each mark's due integrations. Reads launch in order
    as slots open. A row held for capacity keeps its mark, while an initial
    launch still has to enter within the keeper's five-second window.
    Each entry rechecks the row after preparation and records its own start
    and finish. ``warmed`` is credentials already resolved for this wake.
    """
    # The ask is the moment the worker brought to this call. Reading the wall
    # clock here would let the load itself move the decision. The guard later
    # in the attempt is the clock that can refuse the call.
    ask_at = _as_utc(now)
    with connection.cursor() as cursor:
        cursor.execute(LOAD + """
            ORDER BY i.run_order, array_position(%s::text[], i.integration_key), i.integration_key
        """, (list(DEFAULT_RUN_ORDER),))
        rows = cursor.fetchall()
        beat = read_beat(cursor)
        max_threads = read_max_threads(cursor)
        running = running_integrations(cursor)
    due = []
    for raw in rows:
        if not raw[1] or raw[0] in running:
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
    # Cohort threads share this session for short writes. Independent wakes use
    # their own connections and gates.
    gate = threading.Lock()
    for mark in order:
        members = groups[mark]
        try:
            if _attempt_together(
                connection, members, max_threads=max_threads, now=mark, environ=environ,
                registry=registry, transport=transport, sleep=sleep, prober=prober,
                log=log, clock=clock, completed=completed, wall=wall, warmed=warmed, gate=gate,
            ) == "missed":
                missed = True
        except Exception as exc:
            if log:
                log(f"collector cohort failed {type(exc).__name__}")
    if record_counts is not None:
        for row in due:
            if "settlement_records" in row:
                key = row["key"]
                record_counts[key] = record_counts.get(key, 0) + row["settlement_records"]
    if missed:
        # Inside the window this would no-op. The wall clock has left it, so the
        # next boundary is the one stored.
        defer_missed_auto(connection, wall() if wall is not None else ask_at)
    housekeep(connection, _as_utc(wall()) if wall is not None else now, log)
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
        "cadence_mode": raw[14] or "auto",
        "aligned_beat": raw[15] or DEFAULT_BEAT,
        "partial_retries": raw[16] or 0,
        "revision": raw[17],
        "last_fire_mark": raw[18],
        "has_state": raw[19],
        "request_budget": int(raw[20] or 60),
        "failure_backoff": bool(raw[21]),
        "capture_generation": raw[22],
        "capture_credential_digest": raw[23],
        "secrets": [],
    }


def _row_partial(row):
    """A coverage retry stays off the beat."""
    return bool(row.get("partial_retries"))


def _on_auto_mark(row, mark):
    """An automatic beat mark. A manual pin and a partial retry are not one."""
    if (row.get("cadence_mode") or "auto") == "manual" or row.get("partial"):
        return False
    mark = _as_utc(mark).replace(microsecond=0)
    return snap_down(mark, row["beat"]) == mark


def _consult(row, moment):
    """The keeper's answer for this row. A stored due that was already spent is not a second yes."""
    beat = int(row["beat"])
    mode = row.get("cadence_mode") or "auto"
    seconds = effective_cadence(mode, row.get("cadence"), row.get("aligned_beat"), beat)
    due = None if row.get("due_at") is None else _as_utc(row["due_at"])
    return ask(
        moment, beat, due=due, mode=mode, cadence=seconds, partial=bool(row.get("partial")),
        last_mark=row["last_fire_mark"],
    )


def _secrets(credentials, runtime):
    """Environment values plus credentials issued inside the poll. Order does not matter; blanks are dropped."""
    values = secret_values(credentials)
    for value in runtime or []:
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return list(dict.fromkeys(values))


def _attempt_together(connection, rows, *, max_threads, **kwargs):
    """Launch in order, replacing whichever occupied slot finishes first."""
    log = kwargs.get("log")
    wall = kwargs.get("wall")
    now = kwargs["now"]
    gate = kwargs["gate"]
    threads = []
    finished = SimpleQueue()
    results = {}
    reserved = set()
    admitted_at = None

    def read(ctx, launched):
        try:
            results[ctx["row"]["key"]] = _finish_entry(ctx, launched, finished)
        finally:
            launched.set()

    try:
        # Publish the whole cohort before any read can block the tail.
        with gate, _planning_lock(connection):
            for row in rows:
                key = row["key"]
                if _poll_lock(connection, key):
                    reserved.add(key)

        for row in rows:
            key = row["key"]
            if key not in reserved:
                continue
            slot = None
            handed_off = False
            try:
                while slot is None:
                    with gate:
                        slot = _take_read_slot(connection, key, max_threads)
                    if slot is None:
                        if admitted_at is None:
                            admitted_at = _as_utc(wall()) if wall is not None else now
                        # A read in another wake can free a slot without notifying us.
                        try:
                            finished.get(timeout=0.1)
                        except Empty:
                            pass

                ctx = _open_poll(connection, row, admitted_at=admitted_at, **kwargs)
                if ctx == "missed":
                    results[key] = ctx
                elif ctx is not None:
                    launched = threading.Event()
                    if len(rows) == 1:
                        handed_off = True
                        read(ctx, launched)
                        continue
                    thread = threading.Thread(target=read, args=(ctx, launched), name=f"collector-{key}")
                    thread.start()
                    handed_off = True
                    threads.append(thread)
                    launched.wait()
                    if admitted_at is None and slot == max_threads and ctx.get("run_id") is not None:
                        admitted_at = ctx["started"]
            except Exception as exc:
                if log:
                    log(f"collector {key} failed {type(exc).__name__}")
            finally:
                if not handed_off:
                    with gate:
                        if slot is not None:
                            _integration_lock(connection, READ_LOCK_NAMESPACE, key, release=True)
                        _poll_lock(connection, key, release=True)
                reserved.remove(key)
    finally:
        with gate:
            for key in reserved:
                _poll_lock(connection, key, release=True)
        for thread in threads:
            thread.join()
    missed_keys = {key for key, result in results.items() if result == "missed"}
    if missed_keys:
        defer_missed_auto(connection, wall() if wall is not None else now, only_keys=missed_keys)
    return "missed" if missed_keys and "ran" not in results.values() else None


def _finish_entry(ctx, launched, finished):
    """Spend the mark in a short transaction and settle under the per-key lock."""
    connection = ctx["connection"]
    key = ctx["row"]["key"]
    borrowed = _borrow_dispatch_connection(connection)
    slot_held = True
    try:
        with _poll_connection(ctx) as poll_connection:
            invoke = _bound_poll(ctx, poll_connection)
            mark = ctx["row"].get("mark") or ctx["now"]
            with ctx["gate"]:
                with _planning_lock(connection):
                    decision = _claim_entry(ctx, mark)
                if decision != "ran":
                    return decision
                if key in INTEGRATION_KEYS and poll_connection is connection:
                    read = _run_entry(ctx, invoke)
                else:
                    read = None
            launched.set()
            if read is None:
                read = _run_entry(ctx, invoke)
            with ctx["gate"]:
                _integration_lock(connection, READ_LOCK_NAMESPACE, key, release=True)
                slot_held = False
                finished.put(None)
                _close_poll(ctx, *read)
            return "ran"
    except Exception as exc:
        if ctx["log"]:
            ctx["log"](f"collector {key} failed {type(exc).__name__}")
        return None
    finally:
        try:
            with ctx["gate"]:
                if slot_held:
                    _integration_lock(connection, READ_LOCK_NAMESPACE, key, release=True)
                    finished.put(None)
                _poll_lock(connection, key, release=True)
        finally:
            _return_dispatch_connection(connection, borrowed)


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


def _credential_names(row):
    """Names resolved before the poll. Plaid adds each item's vault key."""
    key = row["key"]
    if key in INTEGRATION_KEYS:
        return (*CLIENT_ENV, KEY_ENV)
    names = row["credential_env"]
    if key in {"plaid", "plaid_demo"}:
        from apps.commondata.collector.pollers.plaid import credential_names

        return credential_names(names, row.get("settings"))
    return names


def _cached_credentials(connection, row, environ, warmed):
    """``(kind, payload)`` for this integration. ``warmed`` remembers the pair for the wake."""
    key = row["key"]
    names = _credential_names(row)
    if key == "quickbooks_demo":
        # OAuth app credentials must be stored for the sandbox connection.
        environ = {KEY_ENV: environ.get(KEY_ENV, "")}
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


def _insert_run(connection, key, started):
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.collector_run (integration_key, started_at) VALUES (%s, %s) RETURNING id",
                (key, started),
            )
            return cursor.fetchone()[0]


def _open_poll(connection, row, *, now, environ, registry, transport, sleep, prober, log, clock, completed, wall, gate, warmed=None, started=None, admitted_at=None):
    """Resolve credentials for one opened poll. ``None`` means it will not be called.

    ``"missed"`` means the boundary's second was left before preparation finished.
    A poll that can still be called does not record its mark here. The invocation
    records that mark, after signature binding. ``now`` stays the scheduled cut.
    """
    with gate:
        ctx = _open_prepared(
            connection, row, now=now, environ=environ, registry=registry, transport=transport,
            sleep=sleep, prober=prober, log=log, clock=clock, completed=completed, wall=wall,
            warmed=warmed, started=started, admitted_at=admitted_at,
        )
    if isinstance(ctx, dict):
        ctx["gate"] = gate
    return ctx


def _open_prepared(connection, row, *, now, environ, registry, transport, sleep, prober, log, clock, completed, wall, warmed=None, started=None, admitted_at=None):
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
    with _planning_lock(connection), transaction.atomic(using=connection.alias):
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
        yes, _, current_mark = _consult(current, admitted_at or moment)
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
              finished=finished, wall=wall)
        return None
    if cred_error is not None:
        kind, payload = cred_error
        if kind == "not_configured":
            _finish(connection, row, run_id, now, completed=completed, finished=finished, wall=wall,
                    outcome="skipped", error_class=None,
                    failures=row["failures"], success_at=None, store_success=False, cursor_value=None,
                    store_cursor=False, store_error=False)
            if log:
                log(f"collector {key} skipped")
            return None
        _fail(connection, row, run_id, now, payload, log, completed=completed, finished=finished, wall=wall)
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
        "prober": prober, "caller_atomic": connection.in_atomic_block, "admitted_at": admitted_at,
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

    Resolve the thread-local proxy on the dispatch thread so cohort writes use
    the dispatch session, including when the caller has an open transaction.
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


@contextmanager
def _planning_lock(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", (DISPATCH_LOCK,))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", (DISPATCH_LOCK,))


def _claim_entry(ctx, mark):
    """Recheck the keeper after binding and commit the mark before the network read."""
    connection = ctx["connection"]
    row = ctx["row"]
    key = row["key"]
    wall = ctx["wall"]
    try:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            # Take the row before the clock, matching owner changes.
            _lock_row(cursor, key, nowait=True)
            _clock_lock(cursor)
            cursor.execute(LOAD_ONE, (key,))
            raw = cursor.fetchone()
            if raw is None or not raw[1]:
                return None
            current = _integration(raw)
            current["beat"] = read_beat(cursor)
            current["partial"] = _row_partial(current)
            if not _same_row(current, row):
                return None

            run_id = _insert_run(connection, key, ctx["started"])
            _record_mark(connection, current.copy(), key, mark)
            moment = _as_utc(wall()) if wall is not None else _as_utc(ctx["started"])
            # The mark takes effect at the fire, before settlement chooses the
            # next deadline. A finish after the window cannot hide this fire.
            _record_schedule(cursor, [key], moment)
            keeper_time = ctx.get("admitted_at") or moment
            yes, _, current_mark = _consult(current, keeper_time)
            within_window = abs((keeper_time - _as_utc(mark)).total_seconds()) <= TOLERANCE
            if yes and current_mark == mark and within_window:
                # The vault trigger covers stored replacements immediately. Compare the
                # resolved credentials here to also catch values rotated in the environment.
                digest = salted_hmac(
                    "agora.collector.capture", json.dumps(ctx["credentials"], sort_keys=True),
                    algorithm="sha256",
                ).hexdigest()
                if digest != current["capture_credential_digest"]:
                    cursor.execute("""
                        UPDATE public.collector_integration SET capture_credential_digest = %s
                        WHERE integration_key = %s RETURNING capture_generation
                    """, (digest, key))
                    generation = cursor.fetchone()[0]
                    if generation != row["capture_generation"]:
                        row["capture_generation"] = generation
                        row["cursor"] = None
                cursor.execute("UPDATE public.collector_run SET started_at = %s WHERE id = %s", (moment, run_id))
                cursor.execute("""
                    SELECT bounded_settlement FROM public.collector_integration WHERE integration_key = %s
                """, (key,))
                ctx["bounded_settlement"] = cursor.fetchone()[0]
                ctx["run_id"] = run_id
                ctx["started"] = moment
                if row["due_at"] is None and _on_auto_mark(row, mark):
                    row["due_at"] = mark
                if (current.get("cadence_mode") or "auto") == "manual":
                    # A manual poll drops the stretched wait. Settlement writes the next due.
                    cursor.execute(
                        """
                        UPDATE public.collector_state SET backoff_until = NULL
                        WHERE integration_key = %s AND backoff_until IS NOT NULL
                        """,
                        (key,),
                    )
                return "ran"
            transaction.set_rollback(True, using=connection.alias)
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "55P03":
            raise
        return None
    if _on_auto_mark(current, mark) and moment > mark + timedelta(seconds=TOLERANCE):
        _arm_refused(connection, row, moment)
        return "missed"
    return None


def _run_entry(ctx, invoke):
    row = ctx["row"]
    gate = get_gate()
    token = gate.bind(row["key"], row.get("request_budget"))
    try:
        with _read_spool(ctx) as spool, collecting_records(spool) as built, collecting_secrets() as learned:
            try:
                outcome = invoke()
                if spool is not None and not isinstance(outcome, Outcome):
                    outcome = Outcome(outcome)
            except BudgetExhausted:
                if spool is None:
                    outcome = Outcome(list(built), budget_limited=True, secrets=learned)
                else:
                    spool.select_fallback()
                    outcome = Outcome(budget_limited=True, secrets=learned)
                return outcome, None, _closed(ctx["started"], ctx["wall"])
            except Exception as exc:
                return None, exc, _closed(ctx["started"], ctx["wall"])
        return outcome, None, _closed(ctx["started"], ctx["wall"])
    finally:
        gate.unbind(token)


@contextmanager
def _read_spool(ctx):
    if not ctx.get("bounded_settlement"):
        yield None
        return
    connection = ctx["connection"]
    if ctx["caller_atomic"]:
        spool = Spool(connection, ctx["run_id"])
        ctx["spool"] = spool
        yield spool
        return

    writer = connection.copy(alias="collector_spool")
    spool = Spool(writer, ctx["run_id"])
    ctx["spool"] = spool
    try:
        yield spool
    finally:
        writer.close()


@contextmanager
def _poll_connection(ctx):
    """Keep QuickBooks token rotation independently committed during a dispatch."""
    connection = ctx["connection"]
    if ctx["row"]["key"] not in INTEGRATION_KEYS or ctx["caller_atomic"]:
        yield connection
        return
    # Token refresh must commit before QuickBooks reads the data API, and its
    # network path can use the database while cohort writes use dispatch's session.
    poll_connection = connection.copy(alias="collector_qbo_poll")
    connections[poll_connection.alias] = poll_connection
    try:
        yield poll_connection
    finally:
        try:
            poll_connection.close()
        finally:
            del connections[poll_connection.alias]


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
    beat = int(row.get("beat") or DEFAULT_BEAT)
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
    The start decision in ``_claim_entry`` is the last step before the poll runs.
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
    if row["key"] in INTEGRATION_KEYS:
        kwargs["integration_key"] = row["key"]
        kwargs["connection"] = poll_connection
        kwargs["org_node_id"] = row["org_node_id"]
        kwargs["rbac_domain"] = row["rbac_domain"]
    if row["key"] == "analytics":
        kwargs["allow_legacy_path"] = False
    poll = ctx["poller"].poll
    accepted = inspect.signature(poll).parameters
    if not any(item.kind == inspect.Parameter.VAR_KEYWORD for item in accepted.values()):
        kwargs = {key: value for key, value in kwargs.items() if key in accepted}
    credentials = ctx["credentials"]
    settings = row["settings"]

    def invoke():
        if "state_cursor" in kwargs:
            kwargs["state_cursor"] = row["cursor"]
        return poll(credentials, settings, **kwargs)

    return invoke


def _close_poll(ctx, outcome, exc, finished):
    connection = ctx["connection"]
    row = ctx["row"]
    key = row["key"]
    now = ctx["now"]
    log = ctx["log"]
    completed = ctx["completed"]
    wall = ctx.get("wall")
    run_id = ctx["run_id"]
    settle_started = monotonic()
    if log:
        log(f"collector {key} run={run_id} read_seconds={(finished - ctx['started']).total_seconds():.3f}")
    if isinstance(exc, NotConfigured):
        _finish(connection, row, run_id, now, completed=completed, finished=finished, wall=wall,
                outcome="skipped", error_class=None,
                failures=row["failures"], success_at=None, store_success=False, cursor_value=None,
                store_cursor=False, store_error=False)
        if log:
            log(f"collector {key} skipped")
        return
    if isinstance(exc, PollError):
        _fail(connection, row, run_id, now, exc, log, completed=completed, finished=finished, wall=wall)
        return
    if isinstance(exc, BudgetExhausted):
        exc = None
        outcome = Outcome(budget_limited=True)
    if exc is not None:
        _fail(connection, row, run_id, now, PollError(type(exc).__name__), log, completed=completed,
              finished=finished, wall=wall)
        return
    if not isinstance(outcome, Outcome):
        outcome = Outcome(outcome)
    # Configured credentials and tokens issued during the poll share one guard.
    row["secrets"] = _secrets(ctx["credentials"], outcome.secrets)
    budget_limited = bool(getattr(outcome, "budget_limited", False))
    failed = bool(outcome.failed) and not budget_limited
    error_class = outcome.error_class if failed else None
    spool = ctx.get("spool")
    record_count = spool.selected if spool else len(outcome.records)
    try:
        with settlement_memory(log, row, run_id, record_count):
            staged = _settle_with_binding(ctx, outcome, spool, failed, budget_limited,
                                          error_class, record_count, finished)
    except _CaptureReset:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE public.collector_run SET finished_at = %s, outcome = 'skipped'
                WHERE id = %s
            """, (finished, run_id))
            if spool:
                spool.clear_rows(cursor)
        return
    except Exception as settle_exc:
        _finish(
            connection, row, run_id, now, completed=completed, finished=finished, wall=wall,
            outcome="failed", error_class=type(settle_exc).__name__, failures=row["failures"] + 1,
            success_at=None, store_success=False, cursor_value=None, store_cursor=False, store_error=True,
        )
        if log:
            log(f"collector {key} failed {type(settle_exc).__name__}")
        return
    if log:
        log(f"collector {key} {'failed ' + error_class if failed and error_class else 'failed' if failed else 'settled'}")
        log(
            f"collector {key} run={run_id} settlement_seconds={monotonic() - settle_started:.3f} "
            f"records={record_count} staged={staged} spool_rows={spool.constructed if spool else 0} "
            f"partial={bool(getattr(outcome, 'partial', False))} "
            f"resume_after={getattr(outcome, 'resume_after', None)}"
        )


class _CaptureReset(Exception):
    """The poll's binding is obsolete, so discard its staged facts."""


class _RetrySettlement(Exception):
    """Re-stage against changed configuration in the same generation."""


class _CaptureLockBusy(Exception):
    """An integration lock would wait while settlement holds staged facts."""


def _capture_matches(cursor, row, *, nowait=False):
    if nowait:
        # NOWAIT covers the row; bound the implicit table lock too. An explicit
        # LOCK TABLE here would require broader privileges for agora_collector.
        cursor.execute("SELECT current_setting('lock_timeout')")
        previous_timeout = cursor.fetchone()[0]
        cursor.execute("SET LOCAL lock_timeout = '1ms'")
    try:
        cursor.execute("""
            SELECT capture_generation FROM public.collector_integration
            WHERE integration_key = %s FOR UPDATE
        """ + (" NOWAIT" if nowait else ""), (row["key"],))
    except OperationalError as exc:
        if nowait and isinstance(exc.__cause__, LockNotAvailable):
            raise _CaptureLockBusy from exc
        raise
    matches = cursor.fetchone() == (row["capture_generation"],)
    if nowait:
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", (previous_timeout,))
    return matches


def _settle_with_binding(ctx, outcome, spool, failed, budget_limited, error_class, record_count, finished):
    connection = ctx["connection"]
    row = ctx["row"]
    while True:
        try:
            with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
                return _settle_poll(cursor, ctx, row.copy(), outcome, spool, failed, budget_limited,
                                    error_class, record_count, finished)
        except _RetrySettlement:
            # Capture settings changed without invalidating the poll's generation.
            continue
        except (_CaptureLockBusy, OperationalError) as exc:
            deadlock = isinstance(exc, OperationalError) and isinstance(exc.__cause__, DeadlockDetected)
            if not deadlock and not isinstance(exc, _CaptureLockBusy):
                raise
            # The reset trigger locks integration, then state and facts.
            # Settlement stages facts first. It can take the integration lock
            # only without waiting, or it must release its fact locks before
            # waiting for the reset and deciding whether a retry is valid.
            with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
                if not _capture_matches(cursor, row):
                    raise _CaptureReset from exc
            if deadlock:
                raise


def _settle_poll(cursor, ctx, row, outcome, spool, failed, budget_limited, error_class, record_count, finished):
    run_id = ctx["run_id"]
    now = ctx["now"]
    key = row["key"]
    deferred_capture = []
    complete_datasets = getattr(outcome, "complete_datasets", ())
    capture_complete = not (
        failed or budget_limited or getattr(outcome, "partial", False)
        or getattr(outcome, "resume_after", None) is not None
    )
    gate_counts = {dataset: {} for dataset in complete_datasets}
    empty_datasets = set()
    if not spool:
        empty_datasets.update(record.dataset for record in outcome.records if record.empty)
    stage_counts = {}
    prune_before = getattr(outcome, "prune_before", None)
    prune_datasets = getattr(outcome, "prune_datasets", ())
    # An empty enumeration still carries a cutoff. Staging has to run
    # so sources that were not probed can age out of their endpoints.
    # A budget stop keeps what it read and does not retire the rest.
    if record_count or complete_datasets or (prune_before is not None and prune_datasets):
        stage = stage_spool if spool else stage_records
        extra = {"empty_datasets": empty_datasets} if spool else {}
        staged = stage(
            cursor, row, spool if spool else outcome.records, now,
            complete=capture_complete,
            complete_datasets=complete_datasets,
            present_sources=getattr(outcome, "present_sources", None),
            prune_before=prune_before,
            prune_datasets=prune_datasets,
            gate_counts=stage_counts,
            deferred_capture=deferred_capture,
            **extra,
        )
    else:
        staged = 0
    # Rows left unchanged were not inserted. Health treats any settled
    # fact inside the cadence window as fresh, so the latest fact's
    # staged_at moves. Ask reads the current view, which prefers
    # facts_record_current.last_staged_at, the column the ditto
    # trigger writes when a row is re-verified. Elided rows never
    # insert, so that column moves here, and only for rows compared
    # and left in place. last_seen stays, so the observation and
    # its payload are not rewritten.
    refreshed = getattr(outcome, "refreshed_datasets", ())
    if not failed and refreshed:
        cursor.execute("""
            UPDATE public.facts_fact AS fact
            SET staged_at = %s
            FROM public.facts_endpoint AS endpoint
            WHERE fact.id = endpoint.latest_settled_fact_id
              AND endpoint.integration_key = %s
              AND endpoint.dataset = ANY(%s)
              AND endpoint.org_node_id = %s
              AND endpoint.rbac_domain = %s
              AND fact.state = 'settled'
        """, (now, key, list(refreshed), row["org_node_id"], row["rbac_domain"]))
        for dataset, sources in getattr(outcome, "refreshed_sources", {}).items():
            if dataset not in refreshed or not sources:
                continue
            cursor.execute("""
                UPDATE public.facts_record_current AS current
                SET last_staged_at = %s
                FROM public.facts_endpoint AS endpoint
                WHERE current.endpoint_id = endpoint.id
                  AND endpoint.integration_key = %s
                  AND endpoint.dataset = %s
                  AND endpoint.org_node_id = %s
                  AND endpoint.rbac_domain = %s
                  AND current.source_record = ANY(%s)
                  AND (current.last_staged_at IS NULL OR current.last_staged_at < %s)
            """, (
                now, key, dataset, row["org_node_id"], row["rbac_domain"],
                list(sources), now,
            ))
    gate_counts.update({dataset: {} for dataset in empty_datasets})
    gate_counts.update(stage_counts)
    if not failed:
        for dataset, sources in getattr(outcome, "refreshed_sources", {}).items():
            counts = gate_counts.setdefault(dataset, {})
            counts["returned"] = counts.get("returned", 0) + len(sources)
            counts["staged"] = counts.get("staged", 0) + len(sources)
    for measurement in gate_counts.values():
        for name in ("returned", "staged", "scope", "policy", "declaration", "invalid-clock"):
            measurement.setdefault(name, 0)
        measurement["complete"] = capture_complete
        measurement["refused"] = sum(
            measurement[name] for name in ("scope", "policy", "declaration", "invalid-clock")
        )
    cursor.execute(
        "UPDATE public.collector_run SET dataset_gate = %s WHERE id = %s",
        (Jsonb(gate_counts) if gate_counts else None, run_id),
    )
    if spool:
        spool.clear_rows(cursor)
    if not _capture_matches(cursor, row, nowait=True):
        raise _CaptureReset
    for capture in deferred_capture:
        if capture.configuration_changed():
            raise _RetrySettlement
        capture.finish()
    _finish_cursor(
        cursor, row, run_id, now,
        outcome="failed" if failed else "settled",
        error_class=error_class,
        failures=row["failures"] + 1 if failed else 0,
        success_at=None if failed else now,
        store_success=not failed,
        cursor_value=outcome.cursor,
        store_cursor=outcome.cursor is not None and (not failed or outcome.cursor == {}),
        store_error=True,
        # Failed polls still append history. Only a settled run records what it staged.
        staged_observations=staged if not failed and isinstance(staged, int) else None,
        resume_after=None if failed or budget_limited else getattr(outcome, "resume_after", None),
        rate_limit=getattr(outcome, "rate_limit", None),
        budget_limited=budget_limited,
        completed=ctx["completed"],
        finished=finished,
        wall=ctx.get("wall"),
        log=ctx["log"],
        integration_locked=True,
    )
    return staged


def _fail(connection, row, run_id, now, exc, log, *, completed=None, finished=None, wall=None):
    record = Record("_attempt", "poll", state="failed", error_class=exc.error_class)
    with settlement_memory(log, row, run_id, 1), transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            stage_records(cursor, row, [record], now)
            _finish_cursor(
                cursor, row, run_id, now, outcome="failed", error_class=exc.error_class,
                failures=row["failures"] + 1, success_at=None, store_success=False,
                cursor_value=None, store_cursor=False, store_error=True,
                rate_limit=getattr(exc, "rate_limit", None),
                retry_after=getattr(exc, "retry_after", None),
                completed=completed, finished=finished, wall=wall,
            )
    if log:
        log(f"collector {row['key']} failed {exc.error_class}")


def _finish(connection, row, run_id, now, *, completed=None, finished=None, wall=None, **fields):
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            _finish_cursor(
                cursor, row, run_id, now, completed=completed, finished=finished, wall=wall, **fields,
            )


def _finish_cursor(cursor, row, run_id, now, *, outcome, error_class, failures, success_at, store_success, cursor_value, store_cursor, store_error, staged_observations=None, resume_after=None, rate_limit=None, budget_limited=False, retry_after=None, completed=None, finished=None, wall=None, log=None, integration_locked=False):
    # Row lock first, then the clock lock: the sidecar holds the integration row
    # before it rebases. The reload replaces the clock this poll started with.
    if not integration_locked:
        _lock_row(cursor, row["key"])
    _clock_lock(cursor)
    _reload_clock(cursor, row)
    secrets = row.get("secrets") or []
    beat = int(row["beat"])
    paced_continuation = resume_after is not None and resume_after > 0
    cadence = effective_cadence(
        row.get("cadence_mode") or "auto", row["cadence"], row.get("aligned_beat"), beat,
    )
    manual = (row.get("cadence_mode") or "auto") == "manual"
    ordinary = _manual_due(row.get("due_at"), now, cadence) if manual else next_auto_due(now, cadence, beat)
    backoff_until = None
    if budget_limited:
        # Our own cap. The next cycle is the ordinary cadence, not an early retry
        # and not a failure streak.
        due = ordinary
        cadence_anchor = None
    elif paced_continuation:
        due = floor_due(_recorded_at(now, completed), cadence, math.ceil(resume_after), beat)
        # The sweep resumes on the beat. The ordinary cadence resumes after that poll.
        cadence_anchor = None
    elif failures and row.get("failure_backoff"):
        anchor = _backoff_anchor(now, completed)
        policy = anchor + timedelta(seconds=_backoff_seconds(cadence, failures, retry_after))
        cadence_anchor = now
        # The policy deadline is the next attempt even when it lands on the
        # ordinary cadence, and even when that cadence would fall later.
        # Recording it keeps Health from pulling the row forward as a partial
        # retry and keeps a grid snap from moving the wait.
        due = policy
        backoff_until = policy
    else:
        cadence_anchor = now
        # A late wake keeps a manual pin's phase. Counting from the wake would stretch a 90s pin.
        due = ordinary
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
             throttle_streak, resolved_credential_names, rate_limit, paced_continuation,
             cadence_anchor, backoff_until)
        VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, %s, %s, %s)
        ON CONFLICT (integration_key) DO UPDATE SET
            due_at = EXCLUDED.due_at,
            cursor = CASE WHEN %s THEN EXCLUDED.cursor ELSE collector_state.cursor END,
            last_success_at = CASE WHEN %s THEN EXCLUDED.last_success_at ELSE collector_state.last_success_at END,
            consecutive_failures = EXCLUDED.consecutive_failures,
            last_error_class = CASE WHEN %s THEN EXCLUDED.last_error_class ELSE collector_state.last_error_class END,
            throttle_streak = 0,
            paced_continuation = EXCLUDED.paced_continuation,
            cadence_anchor = EXCLUDED.cadence_anchor,
            backoff_until = EXCLUDED.backoff_until,
            partial_retries = CASE WHEN EXCLUDED.cadence_anchor IS NULL THEN 0 ELSE collector_state.partial_retries END,
            resolved_credential_names = COALESCE(EXCLUDED.resolved_credential_names, collector_state.resolved_credential_names),
            rate_limit = CASE WHEN %s THEN EXCLUDED.rate_limit ELSE collector_state.rate_limit END
        RETURNING partial_retries
    """, (
        row["key"], due, Jsonb(cursor_value) if cursor_value is not None else None, success_at, failures, error_class,
        row.get("resolved_credential_names"), Jsonb(stored_limit) if store_rate else None,
        paced_continuation, cadence_anchor, backoff_until,
        store_cursor, store_success, store_error, store_rate,
    ))
    retries = cursor.fetchone()[0]
    if outcome == "settled" and retries:
        # Settlement owns this key even when housekeep is locked or sees it running.
        try:
            with transaction.atomic(using=cursor.db.alias):
                clear_settled_retry(cursor, row["key"], finished or now)
        except Exception as exc:
            if log:
                log(f"collector {row['key']} retry clear failed {type(exc).__name__}")
    # The run's finished_at is the return. The schedule takes effect at this write,
    # after the row lock and the clock lock, not at the return captured above.
    _record_schedule(cursor, [row["key"]], _schedule_in_effect(now, wall, completed))


def clear_active_backoff(cursor, key, *, moment=None):
    """Drop a stretched wait. The failure count stays. The next due is ordinary cadence."""
    moment = _as_utc(moment or datetime.now(timezone.utc))
    cursor.execute("""
        SELECT s.backoff_until, coalesce(i.cadence_mode, 'auto'), i.cadence_seconds, i.aligned_beat_seconds
        FROM public.collector_integration i
        LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
        WHERE i.integration_key = %s
    """, (key,))
    found = cursor.fetchone()
    if found is None or found[0] is None:
        return
    _mode, cadence, aligned = found[1], found[2], found[3]
    beat = read_beat(cursor)
    seconds = effective_cadence(_mode, cadence, aligned, beat)
    if _mode == "manual":
        due = moment + timedelta(seconds=int(seconds))
    else:
        due = next_auto_due(moment, seconds, beat)
    cursor.execute("""
        UPDATE public.collector_state
        SET backoff_until = NULL, due_at = %s
        WHERE integration_key = %s AND backoff_until IS NOT NULL
    """, (due, key))


def _backoff_anchor(now, completed):
    """When the backoff wait starts. A missing finish clock stays on the poll's ``now``."""
    if completed is None:
        return _as_utc(now)
    moment = completed()
    if not isinstance(moment, datetime):
        return _as_utc(now)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    started = _as_utc(now)
    return moment if moment >= started else started


def _backoff_seconds(cadence, failures, retry_after):
    """The wait after this failure. Doubling stops at one day. Retry-After is a floor."""
    interval = max(int(cadence), 1)
    for _step in range(max(int(failures) - 1, 0)):
        if interval >= MAX_SECONDS:
            interval = MAX_SECONDS
            break
        interval = min(interval * 2, MAX_SECONDS)
    floor = 0
    if retry_after is not None and not isinstance(retry_after, bool):
        try:
            hint = float(retry_after)
        except (TypeError, ValueError):
            hint = 0
        if math.isfinite(hint) and hint > 0:
            floor = math.ceil(hint)
    return max(interval, floor)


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
