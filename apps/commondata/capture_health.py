"""Capture-mode setting and the staged health counts Integration health reads.

Health reads serve the last committed snapshot. Collector housekeeping and the
web background loop refresh the counts from staged facts. Latency and dedup
columns stay as their own writers left them.

A manual mode choice pins the row. Automatic releases it to the collector's
promotion worker. Both writers serialize changes on the integration row.
A post names the field that changed. The mode and the pin that field did not
change are read from the locked row, so an open card cannot put an old mode back.
"""
import json
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections, transaction

from apps.commondata.collector.capture import audit_mode
from apps.commondata.collector.compression import standoff_credit_counts_sql, stored_observation_counts_sql
from apps.commondata.collector.health import PARTIAL_RETRY_BOUND
from apps.commondata.collector.heartbeat import beat_badge, effective_cadence, read_beat
from apps.commondata.integration_labels import connection_label
from apps.core.badges import API_BROKEN, API_CONNECTED, API_PARTIAL
from apps.core.services import utcnow

logger = logging.getLogger(__name__)

MODES = ("off", "shadow", "on")
HOLDS = ("pinned", "automatic")
PIN_REASON = "Set from Integration health."
RELEASE_REASON = "Handed back to the promotion worker."
CAPTURE_MODE_NOTE = (
    "Off appends full observations. Shadow measures potential savings while appending full observations. "
    "On can store unchanged observations as references. Changing the mode pins the integration. "
    "Automatic applies when the mode is left unchanged, and hands it back to the worker. "
    "An enabled integration reads as staging nothing when its latest settled run inserted no data "
    "observations. Poll-attempt rows are not data. History appended by a failed poll, or removed by "
    "retention, does not change that reading. It changes when a later settled run inserts data. "
    "API status checks which configured datasets staged within twice the polling cadence. "
    "A QuickBooks sweep that continues on later beats keeps datasets it already read covered while those slices succeed. "
    "Consecutive failures and last success are the collector's own state. "
    "Partial retry is the early poll after a settled run staged only part of the configured "
    "datasets. It stops at its bound. A 429 wait is a different clock. "
    "The rate limit line is the last poll's RateLimit-Limit, RateLimit-Remaining, and RateLimit-Reset."
)
# The reading of capture_totals. Integration health does not render this banner.
CAPTURE_TOTALS_NOTE = (
    "Totals from the latest staged snapshot. Staged-read latency is the latest sample, not a sum. "
    "Staging nothing counts enabled integrations in that state. Consecutive failures are a sum. "
    "Last success is the latest time. Dedup counters stay not active until the capture engine is running. "
    "Partial retries counts integrations the collector is re-polling early after partial coverage. "
    "Compression is N:1, snapshots stored to the every-beat baseline. "
    "The baseline adds the Dittos retention kept and the beats cadence stood off. "
    "Both observation counts are the rows retention kept. A current pointer inside that set counts. "
    "A standoff beat counts while the endpoint still holds a snapshot from that beat or earlier. "
    "Nothing here changes capture."
)
_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")

_REFRESH = f"""
    INSERT INTO public.collector_capture_stat AS stat (
        integration_key, measured_at, captures, changes, records, history_rows, staged_observations,
        full_writes, stored_dittos, skipped_full_writes
    )
    SELECT i.integration_key, %s,
           COALESCE(runs.captures, 0),
           COALESCE(facts.changes, 0),
           COALESCE(pointers.records, 0),
           COALESCE(facts.history_rows, 0),
           settled.staged_observations,
           COALESCE(writes.full_writes, 0),
           COALESCE(writes.stored_dittos, 0),
           COALESCE(skips.skipped_full_writes, 0)
    FROM public.collector_integration AS i
    LEFT JOIN (
        SELECT integration_key, count(*) AS captures
        FROM public.collector_run
        WHERE outcome = 'settled'
        GROUP BY integration_key
    ) AS runs ON runs.integration_key = i.integration_key
    LEFT JOIN LATERAL (
        -- Written once, when that run finished. Copying it again on refresh does not
        -- follow live history: a failed poll can append, and retention can prune.
        SELECT staged_observations
        FROM public.collector_run
        WHERE integration_key = i.integration_key
          AND outcome = 'settled'
        ORDER BY finished_at DESC NULLS LAST, id DESC
        LIMIT 1
    ) AS settled ON true
    LEFT JOIN (
        -- ``_attempt`` is a poll marker, not a data observation. Counting it as history
        -- made QuickBooks look staged when the fleet audit found only those rows.
        SELECT endpoint.integration_key,
               count(*) FILTER (
                   WHERE fact.state = 'settled' AND fact.is_change AND fact.marker <> 'ditto' AND endpoint.dataset <> '_attempt'
               ) AS changes,
               count(*) FILTER (WHERE endpoint.dataset <> '_attempt') AS history_rows
        FROM public.facts_fact AS fact
        JOIN public.facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
        GROUP BY endpoint.integration_key
    ) AS facts ON facts.integration_key = i.integration_key
    LEFT JOIN (
        -- Snapshots and Dittos are the observations retention kept. Standoff
        -- credits count while one of those snapshots still reaches the beat.
        {stored_observation_counts_sql()}
    ) AS writes ON writes.integration_key = i.integration_key
    LEFT JOIN (
        {standoff_credit_counts_sql()}
    ) AS skips ON skips.integration_key = i.integration_key
    LEFT JOIN (
        SELECT endpoint.integration_key, count(*) AS records
        FROM public.facts_record_current AS current
        JOIN public.facts_endpoint AS endpoint ON endpoint.id = current.endpoint_id
        WHERE endpoint.dataset <> '_attempt'
        GROUP BY endpoint.integration_key
    ) AS pointers ON pointers.integration_key = i.integration_key
    ON CONFLICT (integration_key) DO UPDATE SET
        measured_at = EXCLUDED.measured_at,
        captures = EXCLUDED.captures,
        changes = EXCLUDED.changes,
        records = EXCLUDED.records,
        history_rows = EXCLUDED.history_rows,
        staged_observations = EXCLUDED.staged_observations,
        full_writes = EXCLUDED.full_writes,
        stored_dittos = EXCLUDED.stored_dittos,
        skipped_full_writes = EXCLUDED.skipped_full_writes
    -- A slower writer can reach the upsert after a newer snapshot commits.
    WHERE stat.measured_at IS NULL OR stat.measured_at <= EXCLUDED.measured_at
"""


class CaptureModeError(Exception):
    """The posted capture mode could not be stored. ``message`` is safe to show."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def refresh_capture_stats(connection, now):
    """Upsert count snapshots. Leaves latency and dedup columns alone."""
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute(_REFRESH, (now,))


def note_staged_read(integration, latency_ms, when=None):
    """Record one staged-read sample. A failure here does not fail the read.

    The insert sits in its own savepoint. A missing integration row, or any other
    error, must not abort the caller's transaction: Ask still has to return.
    """
    if not isinstance(integration, str) or not _KEY.fullmatch(integration):
        return
    latency = max(0, int(latency_ms))
    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return
    try:
        with transaction.atomic(using=alias):
            with connections[alias].cursor() as cursor:
                cursor.execute("""
                    INSERT INTO public.collector_capture_stat
                        (integration_key, read_latency_ms, read_measured_at)
                    SELECT %s, %s, %s
                    WHERE EXISTS (
                        SELECT 1 FROM public.collector_integration
                        WHERE integration_key = %s
                    )
                    ON CONFLICT (integration_key) DO UPDATE SET
                        read_latency_ms = EXCLUDED.read_latency_ms,
                        read_measured_at = EXCLUDED.read_measured_at
                """, (integration, latency, when or utcnow(), integration))
    except Exception as exc:
        logger.warning("capture stat latency was not recorded: %s", type(exc).__name__)


def list_capture_health():
    """One display row per integration from the last committed counts."""
    from apps.moab.services import INTEGRATION_NAMES

    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return []
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT i.integration_key, i.enabled, i.capture_mode, i.capture_pinned,
                   i.capture_set_by, i.capture_set_kind, i.capture_set_at, i.capture_reason,
                   s.measured_at, s.captures, s.changes, s.records, s.history_rows,
                   s.staged_observations,
                   s.read_latency_ms, s.read_measured_at, s.dedup_active, s.dittos, s.volatile_fields,
                   (state.integration_key IS NOT NULL),
                   state.consecutive_failures, state.last_success_at, state.last_error_class,
                   COALESCE(state.partial_retries, 0),
                   state.rate_limit, i.settings,
                   i.cadence_seconds, i.cadence_mode, i.aligned_beat_seconds,
                   COALESCE(state.throttle_streak > 0 OR state.paced_continuation, false), state.due_at,
                   s.full_writes, s.stored_dittos, COALESCE(s.skipped_full_writes, 0)
            FROM public.collector_integration AS i
            LEFT JOIN public.collector_capture_stat AS s ON s.integration_key = i.integration_key
            LEFT JOIN public.collector_state AS state ON state.integration_key = i.integration_key
            ORDER BY i.integration_key
        """)
        stored = cursor.fetchall()
        beat = read_beat(cursor)
        now = utcnow()
        coverage = dataset_health(cursor, [row[0] for row in stored if row[1]], now=now)
    return [_present(row, INTEGRATION_NAMES, coverage.get(row[0]), beat, now) for row in stored]


def staged_dataset_names():
    """Datasets that have a stored fact, per integration.

    ``_attempt`` is the poll marker, not a dataset. Every other stored fact counts,
    including a failed record and a settled empty marker. Probe each endpoint
    with a limit so PostgreSQL can stop at one matching fact.
    """
    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return {}
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT endpoint.integration_key, endpoint.dataset
            FROM public.facts_endpoint AS endpoint
            WHERE endpoint.dataset <> '_attempt'
              AND (
                  SELECT true FROM public.facts_fact AS fact
                  WHERE fact.endpoint_id = endpoint.id
                  LIMIT 1
              )
        """)
        found = {}
        for key, dataset in cursor.fetchall():
            found.setdefault(key, set()).add(dataset)
    return found


def dataset_health(cursor, keys, *, now=None):
    """Read coverage for the same integration rows used by both health surfaces.

    Facts from one staging transaction share a staging time. A failed record in
    that transaction makes the dataset's latest cycle failed even if other records
    in that cycle succeeded. Staging time also covers backdated source observations.

    A dataset stays fresh for twice its configured cadence. Auto uses the
    system heartbeat. Manual uses the saved seconds.

    A QuickBooks slice does not revisit datasets it already read. While the
    stored cursor still owes pages, or has just finished a sweep that resumed,
    and the latest slice succeeded inside that same window, those datasets stay
    covered. A failed dataset, one that has never staged, and a continuation
    that itself falls outside the window still surface.
    """
    from apps.commondata.collector.pollers import REGISTRY

    if not keys:
        return {}
    cursor.execute("""
        SELECT i.integration_key, i.settings, i.credential_env, i.cadence_seconds, i.cadence_mode,
               i.aligned_beat_seconds,
               ARRAY(SELECT name FROM public.collector_credential WHERE integration_key = i.integration_key),
               s.resolved_credential_names, COALESCE(s.consecutive_failures, 0),
               s.cursor, s.last_success_at
        FROM public.collector_integration AS i
        LEFT JOIN public.collector_state AS s ON s.integration_key = i.integration_key
        WHERE i.enabled AND i.integration_key = ANY(%s)
    """, (list(keys),))
    configurations = cursor.fetchall()
    beat = read_beat(cursor)
    now = now or utcnow()
    expected = {}
    failure_markers = {}
    empty_markers = {}
    shape_readers = {}
    requested = []
    cadences = {}
    holds = {}
    for key, document, declared, cadence, mode, aligned, stored, resolved, failures, state_cursor, last_success in configurations:
        poller = REGISTRY.get(key)
        catalog = getattr(poller, "expected_datasets", None)
        markers = getattr(poller, "FAILURE_MARKERS", {})
        if catalog is None:
            # DATASETS is every name poll() can emit, including a failure record
            # or a diagnostic that a healthy run does not stage.
            withheld = set(markers.values()) | set(getattr(poller, "DIAGNOSTIC_DATASETS", ()))
            datasets = tuple(name for name in getattr(poller, "DATASETS", ()) if name not in withheld)
        else:
            present = set(stored).union(resolved or ())
            credentials = dict.fromkeys(set(declared) & present, True)
            datasets = catalog(json.loads(document) if isinstance(document, str) else document, credentials)
        expected[key] = sorted(set(datasets))
        failure_markers[key] = markers
        empty_markers[key] = {
            dataset: marker for dataset, marker in getattr(poller, "EMPTY_MARKERS", {}).items()
            if dataset in expected[key]
        }
        shape_readers[key] = getattr(poller, "shape_observation", None)
        seconds = effective_cadence(mode, cadence, aligned, beat)
        cadences[key] = seconds
        holds[key] = _continuation_hold(poller, failures, last_success, state_cursor, now, seconds)
        cutoff = now - timedelta(seconds=2 * seconds)
        reads = {*expected[key], *failure_markers[key].values(), *empty_markers[key].values(), "_attempt"}
        requested.extend((key, dataset, cutoff) for dataset in reads)
    if not requested:
        return {}
    keys, datasets, cutoffs = zip(*requested)
    cursor.execute("""
        SELECT wanted.integration_key, wanted.dataset, e.latest_settled_fact_id IS NOT NULL,
               latest.staged_at, latest.state, latest.error_class,
               -- Probe only the requested endpoint. EXISTS can be planned as a
               -- hashed scan across integrations.
               COALESCE((
                   SELECT true FROM public.facts_fact AS f
                   WHERE e.id IS NOT NULL AND f.endpoint_id = e.id
                     AND f.staged_at >= wanted.cutoff AND f.state = 'settled'
                   LIMIT 1
               ), false),
               latest.payload #>> '{shape,kind}',
               latest.payload #>> '{shape,fault}',
               wanted.cutoff
        FROM unnest(%s::text[], %s::text[], %s::timestamptz[])
            AS wanted(integration_key, dataset, cutoff)
        JOIN public.collector_integration AS i ON i.integration_key = wanted.integration_key
        LEFT JOIN public.facts_endpoint AS e ON e.integration_key = i.integration_key
            AND e.dataset = wanted.dataset AND e.org_node_id = i.org_node_id AND e.rbac_domain = i.rbac_domain
        LEFT JOIN LATERAL (
            -- facts_fact_latest_cycle is (endpoint_id, staged_at DESC, state).
            -- state ASC is the tie-break: failed sorts before settled when a poll
            -- stamps one staged_at. LIMIT 1 has to follow that index. Sorting the
            -- endpoint's history exceeds the web statement timeout (#474).
            -- The shape keys are one row's payload, not a scan.
            SELECT staged_at, state, error_class, payload
            FROM public.facts_fact
            WHERE e.id IS NOT NULL AND endpoint_id = e.id
            ORDER BY staged_at DESC, state ASC
            LIMIT 1
        ) AS latest ON true
    """, (list(keys), list(datasets), list(cutoffs)))
    facts = {
        (key, dataset): (ever, latest, state, fresh, error_class, shape_kind, shape_fault, cutoff)
        for key, dataset, ever, latest, state, error_class, fresh, shape_kind, shape_fault, cutoff
        in cursor.fetchall()
    }
    return {
        key: (*_dataset_status(
            key, expected[key], facts, failures, failure_markers[key], empty_markers[key],
            shape_readers[key], holds[key],
        ), cadences[key])
        for key, _, _, _, _, _, _, _, failures, _cursor, _success in configurations
    }


def _continuation_hold(poller, failures, last_success, state_cursor, now, seconds):
    """Whether a sliced sweep still covers datasets it has not revisited.

    The poller names the cursor that is one sweep. The slice has to have
    succeeded inside the same two-cadence window, and the row cannot be on a
    failure streak. The dataset's own failed fact is judged separately.
    """
    if not poller or failures or last_success is None:
        return False
    covers = getattr(poller, "continuation_covers_aged_datasets", None)
    if covers is None:
        return False
    if last_success < now - timedelta(seconds=2 * seconds):
        return False
    document = json.loads(state_cursor) if isinstance(state_cursor, str) else state_cursor
    return bool(covers(document))


def _dataset_status(key, datasets, facts, failures, markers, empty_markers, shape_reader, hold_aged=False):
    issues = []
    # Shape notes are dataset_issues. They are not failures, so they do not
    # choose Partial or Broken. A stored fault whose text is the API's "no
    # such data" evidence is shape even when that fact is still the latest
    # row, which is how a failure from before the empty marker can pin a badge.
    problem = False
    fresh_count = 0
    latest_data = None
    for dataset in datasets:
        ever, latest, state, fresh, error_class, shape_kind, shape_fault, cutoff = facts[key, dataset]
        if dataset in markers:
            (
                _, marked_at, marker_state, _, marker_error, marker_kind, marker_fault, _,
            ) = facts[key, markers[dataset]]
            if marker_state == "failed" and (latest is None or marked_at >= latest):
                latest, state, error_class = marked_at, marker_state, marker_error
                shape_kind, shape_fault = marker_kind, marker_fault
        if dataset in empty_markers:
            (
                empty_ever, empty_at, empty_state, empty_fresh, empty_error,
                empty_kind, empty_fault, _,
            ) = facts[key, empty_markers[dataset]]
            # History and freshness combine across the dataset and its empty
            # marker. Latest-state selection stays separate: a shared staging
            # timestamp, or a later failure, keeps the failure visible.
            ever = ever or empty_ever
            fresh = fresh or empty_fresh
            if empty_state == "settled" and (latest is None or empty_at > latest):
                latest, state, error_class = empty_at, empty_state, empty_error
                shape_kind, shape_fault = empty_kind, empty_fault
        evidence = None
        if shape_reader is not None:
            evidence = shape_reader(error_class, shape_kind, shape_fault)
        if evidence is not None:
            # A pre-fix failure is state=failed, so the settled freshness probe
            # misses it. Its own staged_at is still the response's time.
            recent = latest is not None and cutoff is not None and latest >= cutoff
            if fresh or recent or (hold_aged and latest is not None):
                fresh_count += 1
            if latest is not None and (latest_data is None or latest > latest_data):
                latest_data = latest
            issues.append(_shape_issue(dataset, evidence))
            continue
        fresh_count += fresh
        if latest is not None and (latest_data is None or latest > latest_data):
            latest_data = latest
        if state == "failed":
            issues.append(_failed_issue(dataset, ever, error_class))
            problem = True
        elif not ever:
            issues.append(f"{dataset} (never staged)")
            problem = True
        elif not fresh:
            if hold_aged:
                fresh_count += 1
            else:
                issues.append(f"{dataset} (stale)")
                problem = True
    _, attempt, _, _, _, _, _, _ = facts[key, "_attempt"]
    unreachable = failures > 0 and attempt is not None and (latest_data is None or attempt >= latest_data)
    if unreachable or not fresh_count:
        verdict = _badge("api", "API", API_BROKEN, "negative")
    elif problem:
        verdict = _badge("api", "API", API_PARTIAL, "warning")
    else:
        verdict = _badge("api", "API", API_CONNECTED, "positive")
    # ``latest_data`` is the newest staged_at this freshness pass already compared
    # to the cadence window. Callers report it; they do not compute another one.
    return verdict, issues, latest_data


def _failed_issue(dataset, ever, error_class):
    """Health text for a dataset whose latest cycle failed. The error class is the fact's."""
    kind = "failed" if ever else "failed, never staged"
    if isinstance(error_class, str) and error_class:
        return f"{dataset} ({kind}: {error_class})"
    return f"{dataset} ({kind})"


def _shape_issue(dataset, evidence):
    """Health text for a dataset whose latest evidence is the stored shape.

    An empty catalog and an unsupported entity are the same class. The fault
    text is the API response. A kind with no fault text stays the bare label.
    """
    if not isinstance(evidence, str) or evidence in {"empty", "unsupported"}:
        return f"{dataset} (shape)"
    return f"{dataset} (shape: {evidence})"


def capture_totals(rows):
    """The same figures, summed. Latency is the latest sample. Dedup stays not-active until any row is active."""
    staged = [row for row in rows if row["measured"]]
    measured = bool(staged)
    active = [row for row in rows if row["dedup_active"]]
    latest = _latest_latency(rows)
    compression, _baseline, _actual = _compression_from_counts(
        measured,
        sum(row["compression_baseline"] for row in staged),
        sum(row["compression_actual"] for row in staged),
    )
    return {
        "integrations": len(rows),
        "staged": len(staged),
        "figures": [
            _figure("captures", "Captures", _sum(staged, "captures_n") if measured else "Not staged", not measured),
            _figure("changes", "Full-append changes", _sum(staged, "changes_n") if measured else "Not staged", not measured),
            _figure("records", "Records", _sum(staged, "records_n") if measured else "Not staged", not measured),
            _figure("history", "History rows", _sum(staged, "history_n") if measured else "Not staged", not measured),
            _figure("ratio", "Compression", compression[0], compression[1]),
            _figure("latency", "Staged-read latency", latest[0], latest[1]),
            _figure("dittos", "Dittos", _dedup_total(active, "dittos_n"), not active),
            _figure("volatile", "Volatile fields", _dedup_total(active, "volatile_n"), not active),
            _staging_total(measured, rows),
            _failures_total(rows),
            _success_total(rows),
            _partial_retry_total(rows),
        ],
    }


def set_capture_mode(*, actor, integration_key, mode, hold, reason, changed=""):
    """Store one Integration health field. A mode change pins. Automatic releases the pin.

    ``changed`` is ``capture_mode``, ``capture_hold``, or ``capture_reason`` for a
    control that posted on its own. The mode and the pin that control did not
    change come from the locked row. A combined post omits ``changed`` and still
    pins when its mode differs from the row.

    Returns ``updated`` or ``unchanged``. Raises ``CaptureModeError`` for a bad post and
    ``PermissionDenied`` when the actor is not an operator.
    """
    _operator(actor)
    if not isinstance(integration_key, str) or not _KEY.fullmatch(integration_key):
        raise CaptureModeError("Unknown integration.")
    changed = (changed or "").strip()
    if changed and changed not in {"capture_mode", "capture_hold", "capture_reason"}:
        raise CaptureModeError("Unknown field.")
    # A reason edit must not be refused because the open card still holds an old mode.
    if changed in {"", "capture_mode"} and mode not in MODES:
        raise CaptureModeError("Capture mode must be off, shadow, or on.")
    if changed in {"", "capture_hold"} and hold not in HOLDS:
        raise CaptureModeError("Stewardship must be pinned or automatic.")
    text = (reason or "").strip()
    if len(text) > 200:
        raise CaptureModeError("Reason must be 200 characters or fewer.")
    who = (getattr(actor, "email", "") or "").strip() or str(actor.pk)
    if len(who) > 320:
        raise CaptureModeError("The actor identity is too long to store.")

    alias = settings.AGORA_DB_ALIAS
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT capture_mode, capture_pinned, capture_set_by, capture_set_kind, capture_reason,
                   capture_set_at IS NULL, org_node_id
            FROM public.collector_integration
            WHERE integration_key = %s FOR NO KEY UPDATE
        """, (integration_key,))
        current = cursor.fetchone()
        if current is None:
            raise CaptureModeError("Unknown integration.")
        stored_mode, stored_pinned, stored_by, stored_kind, stored_reason, never, node_id = current
        # The beat refresh does not rewrite the open controls. Trust the named
        # field, and keep the mode and pin the operator did not change.
        if changed == "capture_reason":
            if text == (stored_reason or ""):
                return "unchanged"
            cursor.execute("""
                UPDATE public.collector_integration
                SET capture_reason = %s
                WHERE integration_key = %s
            """, (text, integration_key))
            return "updated"
        if changed == "capture_mode":
            if mode == stored_mode:
                return "unchanged"
            pinned, chosen, why = True, mode, text or PIN_REASON
        elif changed == "capture_hold":
            chosen = stored_mode
            if hold == "pinned":
                pinned, why = True, text or PIN_REASON
            else:
                if never and not text:
                    return "unchanged"
                pinned, why = False, text or RELEASE_REASON
        elif mode != stored_mode:
            pinned, chosen, why = True, mode, text or PIN_REASON
        elif hold == "pinned":
            pinned, chosen, why = True, stored_mode, text or PIN_REASON
        else:
            if never and not text:
                return "unchanged"
            pinned, chosen, why = False, stored_mode, text or RELEASE_REASON
        if (chosen, pinned, who, "manual", why) == (stored_mode, stored_pinned, stored_by, stored_kind, stored_reason):
            return "unchanged"
        now = utcnow()
        cursor.execute("""
            UPDATE public.collector_integration
            SET capture_mode = %s, capture_pinned = %s, capture_set_by = %s,
                capture_set_kind = 'manual', capture_set_at = %s, capture_reason = %s
            WHERE integration_key = %s
        """, (chosen, pinned, who, now, why, integration_key))
        if chosen != stored_mode:
            audit_mode(cursor, integration_key, node_id, stored_mode, chosen, why, now, actor=actor)
        if chosen == "off":
            cursor.execute("""
                UPDATE public.collector_capture_stat
                SET dedup_active = false, dittos = NULL, volatile_fields = NULL
                WHERE integration_key = %s
            """, (integration_key,))
    return "updated"


def _operator(actor):
    from apps.access import services as access

    if not getattr(actor, "is_authenticated", False) or not getattr(actor, "is_active", False):
        raise PermissionDenied
    tier, _ = access.access_resolver().access_for(actor.pk)
    if tier not in {"tenant_owner", "tenant_admin"}:
        raise PermissionDenied


def _present(row, names, coverage, beat, _now):
    (key, enabled, mode, pinned, set_by, set_kind, set_at, reason,
     measured_at, captures, changes, records, history, staged_observations,
     latency_ms, latency_at, dedup_active, dittos, volatile,
     has_state, failures, last_success, error_class, partial_retries, rate_limit, document,
     cadence_seconds, cadence_mode, aligned_beat, _server_wait, _due_at,
     full_writes, stored_dittos, skipped_full_writes) = row
    measured = measured_at is not None
    dedup_active = bool(dedup_active)
    has_state = bool(has_state)
    enabled = bool(enabled)
    compression, baseline, actual = _compression(
        measured, full_writes, stored_dittos, skipped_full_writes,
    )
    staging = _staging(enabled, measured, captures, records, history, staged_observations)
    failure = _failures(has_state, failures, error_class)
    success = _success(has_state, last_success)
    limit = _rate_limit(_rate_document(rate_limit))
    if coverage:
        badge, issues, latest_capture_at, seconds = coverage
    else:
        badge, issues, latest_capture_at = None, [], None
        seconds = effective_cadence(cadence_mode, cadence_seconds, aligned_beat, beat)
    return {
        "key": key,
        "name": connection_label(key, names.get(key, key), document),
        "enabled": enabled,
        "enabled_label": "Enabled" if enabled else "Disabled",
        "mode": mode,
        "hold": "pinned" if pinned else "automatic",
        "reason": reason,
        "provenance": _provenance(set_kind, pinned, set_by, set_at),
        "set_at": set_at,
        "measured": measured,
        "captures_n": captures,
        "changes_n": changes,
        "records_n": records,
        "history_n": history,
        "read_latency_ms": latency_ms,
        "read_measured_at": latency_at,
        "dedup_active": dedup_active,
        "dittos_n": dittos,
        "volatile_n": volatile,
        "staging_nothing": staging[2],
        "has_state": has_state,
        "failures_n": None if not has_state else int(failures or 0),
        "error_class": error_class or "",
        "last_success_at": last_success if has_state else None,
        "partial_retries": int(partial_retries or 0),
        "compression_baseline": baseline,
        "compression_actual": actual,
        "badges": _status_badges(
            mode, badge, _compression_badge(compression),
            beat_badge(cadence_mode, seconds),
        ),
        "dataset_issues": issues,
        "latest_capture_at": latest_capture_at,
        "figures": [
            _figure("captures", "Captures", _count(measured, captures), not measured),
            _figure("changes", "Full-append changes", _count(measured, changes), not measured),
            _figure("records", "Records", _count(measured, records), not measured),
            _figure("history", "History rows", _count(measured, history), not measured),
            _figure("ratio", "Compression", compression[0], compression[1]),
            _figure("latency", "Staged-read latency", _latency(latency_ms), latency_ms is None),
            _figure("dittos", "Dittos", _dedup(dedup_active, dittos), not dedup_active or dittos is None),
            _figure("volatile", "Volatile fields", _dedup(dedup_active, volatile), not dedup_active or volatile is None),
            _figure("staging", "Staging", staging[0], staging[1], warn=staging[2]),
            _figure("failures", "Consecutive failures", failure[0], failure[1], warn=failure[2]),
            _figure("success", "Last success", success[0], success[1], when=success[2]),
            _partial_retry_figure(partial_retries),
            _figure("ratelimit", "Rate limit", limit[0], limit[1], warn=limit[2]),
        ],
    }


def _provenance(kind, pinned, set_by, set_at):
    if set_at is None:
        return "Automatic. No switch recorded yet."
    if kind == "worker":
        who = set_by or "the promotion worker"
        return f"Set by the promotion worker ({who})."
    if pinned:
        return f"Pinned by {set_by}."
    return f"Automatic. Handed back by {set_by}."


def _figure(slug, label, value, quiet, *, warn=False, when=None, lead=""):
    return {"slug": slug, "label": label, "value": value, "quiet": quiet and not warn, "warn": warn, "when": when, "lead": lead}


def _staging(enabled, measured, captures, records, history, staged_observations):
    """Whether the latest settled run inserted a data observation.

    ``staged_observations`` is the count stored on that run. Live record and history
    counts keep moving after it: a failed poll can append, and retention can prune
    an expired row as it appends a new one. A run from before the column existed
    leaves the count null; zero data rows still read as staging nothing, because
    poll-attempt rows are already excluded from those counts.
    """
    if not measured:
        return "Not staged", True, False
    if not enabled:
        return "Disabled", True, False
    if int(captures or 0) == 0:
        return "No settled cycle", True, False
    if staged_observations is not None:
        if int(staged_observations) == 0:
            return "Settled, staging nothing", False, True
        return "Settled and staging", False, False
    if int(records or 0) == 0 and int(history or 0) == 0:
        return "Settled, staging nothing", False, True
    return "Settled and staging", False, False


def _failures(has_state, count, error_class):
    if not has_state:
        return "Not staged", True, False
    count = int(count or 0)
    if count > 0 and error_class:
        return f"{count:,} · {error_class}", False, True
    return f"{count:,}", False, count > 0


def _rate_document(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def _rate_limit(snapshot):
    """The last poll's window headers, for the integration card."""
    if not snapshot:
        return "Not reported", True, False
    limit = snapshot.get("limit")
    remaining = snapshot.get("remaining")
    reset = snapshot.get("reset_seconds")
    parts = []
    if isinstance(limit, (int, float)) and not isinstance(limit, bool):
        parts.append(f"{int(limit):,} limit")
    if isinstance(remaining, (int, float)) and not isinstance(remaining, bool):
        parts.append(f"{int(remaining):,} left")
    if isinstance(reset, (int, float)) and not isinstance(reset, bool):
        parts.append(f"resets in {int(reset):,}s")
    if not parts:
        return "Not reported", True, False
    return " · ".join(parts), False, remaining == 0


def _success(has_state, when):
    if not has_state:
        return "Not staged", True, None
    if when is None:
        return "None", False, None
    return "", False, when


def _staging_total(measured, rows):
    if not measured:
        return _figure("staging", "Staging nothing", "Not staged", True)
    count = sum(1 for row in rows if row["staging_nothing"])
    return _figure("staging", "Staging nothing", f"{count:,}", count == 0, warn=count > 0)


def _failures_total(rows):
    stated = [row for row in rows if row["has_state"]]
    if not stated:
        return _figure("failures", "Consecutive failures", "Not staged", True)
    total = sum(row["failures_n"] or 0 for row in stated)
    classes = {row["error_class"] for row in stated if (row["failures_n"] or 0) > 0 and row["error_class"]}
    text = f"{total:,}"
    if len(classes) == 1:
        text = f"{text} · {next(iter(classes))}"
    return _figure("failures", "Consecutive failures", text, False, warn=total > 0)


def _partial_retry_figure(retries):
    """The bounded early poll. Zero reads as not retrying. The bound reads as stopped."""
    count = int(retries or 0)
    if count <= 0:
        return _figure("partial_retry", "Partial retry", "Not retrying", True)
    if count >= PARTIAL_RETRY_BOUND:
        return _figure("partial_retry", "Partial retry", f"Stopped at {PARTIAL_RETRY_BOUND}", False, warn=True)
    return _figure("partial_retry", "Partial retry", f"{count} of {PARTIAL_RETRY_BOUND}", False, warn=True)


def _partial_retry_total(rows):
    count = sum(1 for row in rows if (row.get("partial_retries") or 0) > 0)
    return _figure("partial_retry", "Partial retries", f"{count:,}", count == 0, warn=count > 0)


def _success_total(rows):
    if not any(row["has_state"] for row in rows):
        return _figure("success", "Last success", "Not staged", True)
    samples = [row for row in rows if row["last_success_at"] is not None]
    if not samples:
        return _figure("success", "Last success", "None", False)
    sample = max(samples, key=lambda row: (row["last_success_at"], row["key"]))
    return _figure("success", "Last success", "", False, when=sample["last_success_at"], lead=sample["name"])


def _count(measured, value):
    if not measured:
        return "Not staged"
    return f"{int(value or 0):,}"


def _latency(value):
    if value is None:
        return "Not measured"
    return f"{int(value):,} ms"


def _n_to_1(baseline, actual):
    """Baseline writes to one actual full write. A whole number drops the decimal."""
    shown = f"{baseline / actual:.1f}"
    if shown.endswith(".0"):
        shown = shown[:-2]
    return f"{shown}:1"


def _compression_from_counts(measured, baseline, actual):
    """The N:1 reading. No stored full write has no ratio."""
    if not measured:
        return ("Not staged", True), 0, 0
    baseline = int(baseline or 0)
    actual = int(actual or 0)
    if actual <= 0:
        return ("—", True), baseline, actual
    return (_n_to_1(baseline, actual), False), baseline, actual


def _compression(measured, full_writes, stored_dittos, skipped_full_writes):
    """Snapshots stored against the every-beat baseline.

    The baseline is those snapshots, plus the Dittos retention kept, plus the
    beats cadence stood off while a stored snapshot still reaches them. A
    stored Ditto is a marker kept instead of another full row. No savings
    reads 1:1.
    """
    if not measured:
        return _compression_from_counts(False, 0, 0)
    actual = int(full_writes or 0)
    avoided = int(stored_dittos or 0) + int(skipped_full_writes or 0)
    return _compression_from_counts(True, actual + avoided, actual)


# Owner pairs (E8c).
_MODE_BADGES = {
    "off": ("Off", "neutral"),
    "shadow": ("Shadow", "warning"),
    "on": ("On", "positive"),
}


def _status_badges(mode, api, compression, clock):
    badges = [api] if api else []
    value, tone = _MODE_BADGES.get(mode, (mode, "neutral"))
    badges.append(_badge("mode", "Mode", value, tone))
    badges.append(compression)
    badges.append(clock)
    return badges


def _badge(slug, label, value, tone):
    return {"slug": slug, "label": label, "value": value, "tone": tone}


def _compression_badge(compression):
    """The ratio figure, as the Compression value. A missing ratio stays neutral."""
    text, quiet = compression
    return _badge("ratio", "Compression", text, "neutral" if quiet else "info")


def _dedup(active, value):
    if not active or value is None:
        return "Not active"
    return f"{int(value):,}"


def _dedup_total(active_rows, field):
    if not active_rows:
        return "Not active"
    if all(row[field] is None for row in active_rows):
        return "Not active"
    return f"{sum(row[field] or 0 for row in active_rows):,}"


def _sum(rows, field):
    return f"{sum(row[field] or 0 for row in rows):,}"


def _latest_latency(rows):
    samples = [row for row in rows if row["read_measured_at"] is not None and row["read_latency_ms"] is not None]
    if not samples:
        return "Not measured", True
    sample = max(samples, key=lambda row: (row["read_measured_at"], row["key"]))
    return f"{int(sample['read_latency_ms']):,} ms · {sample['name']}", False
