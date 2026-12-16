"""Schedule ``collector_integration`` rows from the collector loop.

There is no second scheduler. A row is due when it is enabled and it has no ``due_at`` yet or that
time has passed. A disabled row is not an attempt. One integration's failure does not stop the others.
"""
import json
from datetime import timedelta

from django.db import transaction
from psycopg.types.json import Jsonb

from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.http import Http
from apps.commondata.collector.stage import Outcome, Record, stage_records

LOAD = """
    SELECT i.integration_key, i.enabled, i.cadence_seconds, i.timeout_seconds, i.credential_env, i.settings,
           i.org_node_id::text, i.rbac_domain, i.public, s.due_at, s.cursor, s.consecutive_failures
    FROM public.collector_integration i
    LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
    ORDER BY i.integration_key
"""


def cycle(connection, *, now, environ, registry, transport=None, sleep=None, prober=None, log=None):
    """Poll every due integration once. Returns whether any integration was attempted."""
    with connection.cursor() as cursor:
        cursor.execute(LOAD)
        rows = cursor.fetchall()
    attempted = False
    for raw in rows:
        if len(raw) < 2 or not raw[1]:
            continue
        row = _integration(raw)
        if row["due_at"] is not None and row["due_at"] > now:
            continue
        attempted = True
        try:
            _attempt(connection, row, now=now, environ=environ, registry=registry, transport=transport, sleep=sleep, prober=prober, log=log)
        except Exception as exc:
            # Recording the failure can itself fail. The other rows and the heartbeat still run.
            if log:
                log(f"collector {row['key']} failed {type(exc).__name__}")
    return attempted


def _integration(raw):
    settings = raw[5]
    if isinstance(settings, str):
        settings = json.loads(settings)
    cursor = raw[10]
    if isinstance(cursor, str):
        cursor = json.loads(cursor)
    return {
        "key": raw[0],
        "cadence": raw[2],
        "timeout": raw[3],
        "credential_env": list(raw[4] or []),
        "settings": settings or {},
        "org_node_id": raw[6],
        "rbac_domain": raw[7],
        "public": bool(raw[8]),
        "due_at": raw[9],
        "cursor": cursor,
        "failures": raw[11] or 0,
    }


def _credentials(names, environ):
    """Values for the names on the row only. Passwords keep interior spaces; other values are stripped."""
    found = {}
    for name in names:
        raw = environ.get(name, "")
        found[name] = raw.strip("\r\n") if "PASSWORD" in name else raw.strip()
    return found


def _attempt(connection, row, *, now, environ, registry, transport, sleep, prober, log):
    key = row["key"]
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.collector_run (integration_key, started_at) VALUES (%s, %s) RETURNING id",
                (key, now),
            )
            run_id = cursor.fetchone()[0]
    timeout = (min(5, row["timeout"]), row["timeout"])
    http = Http(transport=transport, timeout=timeout)
    credentials = _credentials(row["credential_env"], environ)
    try:
        poller = registry[key]
    except KeyError:
        _fail(connection, row, run_id, now, PollError("unknown_integration"), log)
        return
    try:
        outcome = poller.poll(
            credentials, row["settings"], now=now, timeout=timeout, state_cursor=row["cursor"], http=http, sleep=sleep, prober=prober,
        )
    except NotConfigured:
        _finish(connection, row, run_id, now, outcome="skipped", error_class=None, failures=row["failures"],
                success_at=None, store_success=False, cursor_value=None, store_cursor=False, store_error=False)
        if log:
            log(f"collector {key} skipped")
        return
    except PollError as exc:
        _fail(connection, row, run_id, now, exc, log)
        return
    except Exception as exc:
        _fail(connection, row, run_id, now, PollError(type(exc).__name__), log)
        return
    if not isinstance(outcome, Outcome):
        outcome = Outcome(outcome)
    failed = bool(outcome.failed)
    error_class = outcome.error_class if failed else None
    try:
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                if outcome.records:
                    stage_records(cursor, row, outcome.records, now)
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
                )
    except Exception as exc:
        _finish(
            connection, row, run_id, now, outcome="failed", error_class=type(exc).__name__,
            failures=row["failures"] + 1, success_at=None, store_success=False,
            cursor_value=None, store_cursor=False, store_error=True,
        )
        if log:
            log(f"collector {key} failed {type(exc).__name__}")
        return
    if log:
        log(f"collector {key} {'failed ' + error_class if failed and error_class else 'failed' if failed else 'settled'}")


def _fail(connection, row, run_id, now, exc, log):
    record = Record("_attempt", "poll", state="failed", error_class=exc.error_class)
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            stage_records(cursor, row, [record], now)
            _finish_cursor(
                cursor, row, run_id, now, outcome="failed", error_class=exc.error_class,
                failures=row["failures"] + 1, success_at=None, store_success=False,
                cursor_value=None, store_cursor=False, store_error=True,
            )
    if log:
        log(f"collector {row['key']} failed {exc.error_class}")


def _finish(connection, row, run_id, now, **fields):
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            _finish_cursor(cursor, row, run_id, now, **fields)


def _finish_cursor(cursor, row, run_id, now, *, outcome, error_class, failures, success_at, store_success, cursor_value, store_cursor, store_error):
    due = now + timedelta(seconds=row["cadence"])
    cursor.execute(
        "UPDATE public.collector_run SET finished_at = %s, outcome = %s, error_class = %s WHERE id = %s",
        (now, outcome, error_class, run_id),
    )
    cursor.execute("""
        INSERT INTO public.collector_state
            (integration_key, due_at, cursor, last_success_at, consecutive_failures, last_error_class)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (integration_key) DO UPDATE SET
            due_at = EXCLUDED.due_at,
            cursor = CASE WHEN %s THEN EXCLUDED.cursor ELSE collector_state.cursor END,
            last_success_at = CASE WHEN %s THEN EXCLUDED.last_success_at ELSE collector_state.last_success_at END,
            consecutive_failures = EXCLUDED.consecutive_failures,
            last_error_class = CASE WHEN %s THEN EXCLUDED.last_error_class ELSE collector_state.last_error_class END
    """, (
        row["key"], due, Jsonb(cursor_value) if cursor_value is not None else None, success_at, failures, error_class,
        store_cursor, store_success, store_error,
    ))
