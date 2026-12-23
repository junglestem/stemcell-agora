"""Schedule ``collector_integration`` rows from one collector dispatch.

A row is due when it is enabled and it has no ``due_at`` yet or that time has passed. Cadence is
``cadence_seconds`` on the row (default 300). A disabled row is not an attempt. One integration's
failure does not stop the others. ``target_scope`` is the upstream account, site, or project
the row may publish. Square and UniFi Home stage every site the credential returns. Every
other integration drops a row outside that binding before visibility is assigned. Tokens and session
cookies issued during the poll join the configured credentials in the persistence guard.

A 429 waits. ``due_at`` is at least the server's ``Retry-After`` or ``RateLimit-Reset``, counted
from when that failure is recorded, and that wait doubles while the streak continues, instead of
the row returning at ``cadence_seconds``. The streak counts throttles this policy has already
deferred. Failures already on the row, including a production run of 429s retried at cadence, do
not lengthen the first wait. Time already spent in the poll does not come out of the server's
hint. A settled poll can still set ``resume_after`` when it stopped at the window: the next due
is that wait or the cadence, whichever is longer, and the streak stays clear. The rows it read
are staged, and the cursor keeps the rest. ``rate_limit_per_minute``, when set, is the minimum
gap between requests inside the cycle. The last response's RateLimit snapshot is stored on the
state row for Health & Events.
Requests stay serial. ``concurrency_limit`` is a ceiling the poll already meets by doing one
request at a time; it is not a fan-out.

A settled run whose coverage is only partial is a different wait. The row is pulled
forward by one collector wake, up to a fixed bound, and then left on its cadence.
That retry polls the integration the same way the cadence does. It does not shorten
the rate-limit wait and it does not narrow the datasets the poller fetches.
"""
import inspect
import json
import math
from datetime import datetime, timedelta, timezone

from django.db import transaction
from psycopg.types.json import Jsonb

from apps.commondata.capture_health import refresh_capture_stats
from apps.commondata.collector import vault
from apps.commondata.collector.health import reconcile_integration_health
from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.http import Http
from apps.commondata.collector.pollers.qbo_auth import CLIENT_ENV, KEY_ENV
from apps.commondata.collector.project import guard, guard_text, secret_values
from apps.commondata.collector.stage import Outcome, Record, stage_records

LOAD = """
    SELECT i.integration_key, i.enabled, i.cadence_seconds, i.timeout_seconds, i.credential_env, i.settings,
           i.org_node_id::text, i.rbac_domain, i.public, i.target_scope, i.rate_limit_per_minute,
           s.due_at, s.cursor, s.consecutive_failures, s.throttle_streak
    FROM public.collector_integration i
    LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
    ORDER BY i.integration_key
"""

# Repeated throttles lengthen the wait until a day, and never shorter than the server's own hint.
BACKOFF_CAP_SECONDS = 24 * 3600


def throttle_after(error_class, retry_after):
    """The wait a failure imposes, or ``None`` when the row should come back at its cadence."""
    if retry_after is not None:
        return retry_after
    if error_class == "HTTP_429" or (isinstance(error_class, str) and error_class.endswith("_429")):
        return 0
    return None


def backoff_seconds(cadence, streak, retry_after):
    """Cadence for an ordinary failure. A throttle waits at least the server hint, then doubles.

    ``streak`` is how many throttles this policy has already deferred in a row. It is zero on a
    row whose failures predate the policy, so the first handled throttle uses the server wait
    and the cadence floor. A success or any other outcome clears it.
    """
    if retry_after is None:
        return cadence
    base = max(int(cadence), int(math.ceil(retry_after)))
    shift = min(max(int(streak), 0), 16)
    grown = base * (2 ** shift)
    return min(grown, max(BACKOFF_CAP_SECONDS, base))


def _recorded_at(now, completed):
    """When the attempt finishes. A throttle is counted from here, not from the tick that started it."""
    moment = datetime.now(timezone.utc) if completed is None else completed()
    if not isinstance(moment, datetime):
        return now
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment if moment > now else now


def cycle(connection, *, now, environ, registry, transport=None, sleep=None, prober=None, log=None, clock=None, completed=None):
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
            _attempt(
                connection, row, now=now, environ=environ, registry=registry, transport=transport,
                sleep=sleep, prober=prober, log=log, clock=clock, completed=completed,
            )
        except Exception as exc:
            # Recording the failure can itself fail. The other rows and the heartbeat still run.
            if log:
                log(f"collector {row['key']} failed {type(exc).__name__}")
    # Refresh the staged health snapshot after capture transactions finish.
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
    # The bakeoff does not run here. This process has no composer settings, no
    # moab_ro login, and its owner reads sit on the dummy default database.
    # The deployed web process runs the queued tune on the web database layout.
    return attempted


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
        "secrets": [],
    }


def _secrets(credentials, runtime):
    """Environment values plus credentials issued inside the poll. Order does not matter; blanks are dropped."""
    values = secret_values(credentials)
    for value in runtime or []:
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return list(dict.fromkeys(values))


def _attempt(connection, row, *, now, environ, registry, transport, sleep, prober, log, clock, completed):
    key = row["key"]
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.collector_run (integration_key, started_at) VALUES (%s, %s) RETURNING id",
                (key, now),
            )
            run_id = cursor.fetchone()[0]
    timeout = (min(5, row["timeout"]), row["timeout"])
    rate = row["rate_limit_per_minute"]
    http = Http(
        transport=transport, timeout=timeout,
        min_interval=(60 / rate) if rate else 0, sleep=sleep, clock=clock,
    )
    names = (*CLIENT_ENV, KEY_ENV) if key == "quickbooks" else row["credential_env"]
    try:
        poller = registry[key]
    except KeyError:
        _fail(connection, row, run_id, now, PollError("unknown_integration"), log, completed=completed)
        return
    try:
        credentials = vault.resolve(connection, key, names, environ)
        row["secrets"] = secret_values(credentials)
        # The web process cannot see the worker's legacy environment. Store names
        # only, so health can select the same credential-dependent catalog.
        row["resolved_credential_names"] = sorted(name for name, value in credentials.items() if value and value.strip())
        outcome = _call_poll(
            poller, credentials, row["settings"], now=now, timeout=timeout, state_cursor=row["cursor"],
            http=http, sleep=sleep, prober=prober, target_scope=row["target_scope"],
            **({"connection": connection} if key == "quickbooks" else {}),
            **({"allow_legacy_path": False} if key == "analytics" else {}),
        )
    except NotConfigured:
        _finish(connection, row, run_id, now, completed=completed, outcome="skipped", error_class=None,
                failures=row["failures"], success_at=None, store_success=False, cursor_value=None,
                store_cursor=False, store_error=False)
        if log:
            log(f"collector {key} skipped")
        return
    except PollError as exc:
        _fail(connection, row, run_id, now, exc, log, completed=completed)
        return
    except Exception as exc:
        _fail(connection, row, run_id, now, PollError(type(exc).__name__), log, completed=completed)
        return
    if not isinstance(outcome, Outcome):
        outcome = Outcome(outcome)
    # Configured credentials and tokens issued during the poll share one guard.
    row["secrets"] = _secrets(credentials, outcome.secrets)
    failed = bool(outcome.failed)
    error_class = outcome.error_class if failed else None
    try:
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                complete_datasets = getattr(outcome, "complete_datasets", ())
                staged = stage_records(
                    cursor, row, outcome.records, now,
                    complete=(not failed and not getattr(outcome, "partial", False)
                              and getattr(outcome, "resume_after", None) is None),
                    complete_datasets=complete_datasets,
                    present_sources=getattr(outcome, "present_sources", None),
                ) if outcome.records or complete_datasets else 0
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
                )
    except Exception as exc:
        _finish(
            connection, row, run_id, now, completed=completed, outcome="failed",
            error_class=type(exc).__name__, failures=row["failures"] + 1, success_at=None,
            store_success=False, cursor_value=None, store_cursor=False, store_error=True,
        )
        if log:
            log(f"collector {key} failed {type(exc).__name__}")
        return
    if log:
        log(f"collector {key} {'failed ' + error_class if failed and error_class else 'failed' if failed else 'settled'}")


def _call_poll(poller, credentials, settings, **kwargs):
    accepted = inspect.signature(poller.poll).parameters
    if not any(item.kind == inspect.Parameter.VAR_KEYWORD for item in accepted.values()):
        kwargs = {key: value for key, value in kwargs.items() if key in accepted}
    return poller.poll(credentials, settings, **kwargs)


def _fail(connection, row, run_id, now, exc, log, *, completed=None):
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
                completed=completed,
            )
    if log:
        log(f"collector {row['key']} failed {exc.error_class}")


def _finish(connection, row, run_id, now, *, completed=None, **fields):
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            _finish_cursor(cursor, row, run_id, now, completed=completed, **fields)


def _finish_cursor(cursor, row, run_id, now, *, outcome, error_class, failures, success_at, store_success, cursor_value, store_cursor, store_error, staged_observations=None, retry_after=None, resume_after=None, rate_limit=None, completed=None):
    secrets = row.get("secrets") or []
    streak = int(row.get("throttle_streak") or 0)
    # The exponent is the policy streak, not consecutive_failures. A pre-policy count stays on
    # the row for the operator and does not move this due time. A continuation wait is not a streak.
    waiting_for_reset = resume_after is not None and resume_after > 0
    if retry_after is not None:
        anchor = _recorded_at(now, completed)
        next_streak = streak + 1
        wait = backoff_seconds(row["cadence"], streak, retry_after)
    elif waiting_for_reset:
        anchor = _recorded_at(now, completed)
        next_streak = 0
        wait = max(int(row["cadence"]), int(math.ceil(resume_after)))
    else:
        anchor = now
        next_streak = 0
        wait = backoff_seconds(row["cadence"], streak, None)
    due = anchor + timedelta(seconds=wait)
    stored_limit, store_rate = _stored_rate_limit(rate_limit, secrets)
    if error_class:
        error_class = guard_text(error_class, secrets) or "redacted"
    if store_cursor:
        cursor_value = guard(cursor_value, secrets)
    if staged_observations is not None and (not isinstance(staged_observations, int) or staged_observations < 0):
        staged_observations = None
    cursor.execute(
        "UPDATE public.collector_run SET finished_at = %s, outcome = %s, error_class = %s, staged_observations = %s WHERE id = %s",
        (now, outcome, error_class, staged_observations, run_id),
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


def _stored_rate_limit(rate_limit, secrets):
    """The header snapshot, or nothing when this poll did not report one."""
    if not isinstance(rate_limit, dict):
        return None, False
    return guard(rate_limit, secrets), True
