"""Stage one source record per fact. The newest settled fact of a dataset is the endpoint pointer.

``v_shared_facts.is_current`` is that one endpoint pointer. A dataset can hold many source records;
the current row of a record is its latest settled observation, held in ``facts_record_current`` and
exposed to Ask as ``v_shared_current_facts``. Token-like keys are stored as ``{"present": true}``.
"""
import json
from collections import Counter, defaultdict

from psycopg.types.json import Jsonb

from apps.commondata.collector.capture import Capture, payload_hash
from apps.commondata.collector.project import guard, guard_text
from apps.commondata.collector.scope import scope_allows


class Record:
    """One staged observation.

    ``snapshot`` opts a stable source identity into comparison across polls.
    The default is append-only for events and records with uncertain identity.
    """

    def __init__(self, dataset, source_record, payload=None, *, state="settled", error_class=None,
                 source_revision=None, observed_at=None, keep=None, prune_before=None, scope=None, snapshot=False):
        self.dataset = dataset
        self.source_record = str(source_record)
        self.payload = payload
        self.state = state
        self.error_class = error_class
        self.source_revision = source_revision
        self.observed_at = observed_at
        self.keep = keep
        self.prune_before = prune_before
        # Upstream account, site, or project this observation belongs to. Square keeps the
        # declaration and stages the row. Every other integration drops it unless
        # collector_integration.target_scope names that identity.
        self.scope = scope
        self.snapshot = snapshot


class Outcome:
    """What one poll read. ``cursor`` is non-secret bookkeeping and is stored only after a settled run.

    ``secrets`` are credentials the poller obtained while it ran (a bearer token, a session cookie).
    They stay in memory and join the persistence guard. They are not stored.

    ``resume_after`` is seconds a settled poll still wants to wait before the next cycle, so a
    sweep that stopped at the rate-limit window comes back when that window opens. It is not a
    failure and it does not start a throttle streak. ``rate_limit`` is the last response's
    Limit / Remaining / Reset snapshot.

    ``partial`` marks an incomplete poll even when individual observations settled.
    ``complete_datasets`` explicitly names authoritative enumerations, including empty ones.
    ``present_sources`` holds ids enumerated on earlier polls of that same sweep, so the
    poll that finishes it does not treat those rows as absent.
    """

    def __init__(self, records=None, cursor=None, failed=False, error_class=None, secrets=None,
                 resume_after=None, rate_limit=None, complete_datasets=(), partial=False, present_sources=None):
        self.records = list(records or [])
        self.cursor = cursor
        self.failed = failed
        self.error_class = error_class
        self.secrets = [secret for secret in (secrets or []) if isinstance(secret, str) and secret.strip()]
        self.resume_after = resume_after
        self.rate_limit = rate_limit
        # Only datasets fully enumerated by this sweep may retire missing records.
        self.complete_datasets = frozenset(complete_datasets)
        self.partial = partial
        self.present_sources = {
            str(dataset): frozenset(str(source) for source in sources)
            for dataset, sources in (present_sources or {}).items()
        }


def stage_records(cursor, integration, records, now, *, complete=True, complete_datasets=(), present_sources=None):
    """Insert admitted facts and point each touched endpoint at its newest settled fact.

    Visibility (org node, domain, public) is assigned here. A reader sees a fact only when
    that visibility admits them. Square and UniFi Home stage every returned row: an empty
    binding and a site binding are not intake cuts. A declared site still has to match the
    payload. A Square location's declared site has to be that location's id. Every other
    integration still drops a row whose upstream identity is outside ``target_scope``.

    Returns how many settled data observations this call inserted. ``_attempt`` rows and
    rows the unique key already held are not counted. A settled run stores that count so
    Health & Events does not infer staging from live table sizes.

    ``content_changed`` is whether an admitted payload, or the set of source records,
    differs from what was already current. Tuning reads that, not the insert.
    """
    records = list(records)
    secrets = integration.get("secrets") or []
    target_scope = integration.get("target_scope") or {}
    touched = {}
    staged = 0
    admitted_count = 0
    content_changed = False
    prior = {}
    seen = {}
    measurements = []
    admitted = [record for record in records if _admits(integration, target_scope, record)]
    # A scope drop means this batch is not the poll the caller described. A failed row
    # that did not opt into capture is an isolated fact: QuickBooks records a validation
    # fault per type and continues, and that fault does not make the finished lists incomplete.
    # A failed snapshot row does.
    complete = complete and len(admitted) == len(records) and all(
        record.state == "settled" or not record.snapshot for record in records
    )
    capture = None
    if any(record.snapshot for record in admitted) or (complete and complete_datasets):
        capture = Capture(cursor, integration, now, complete=complete)
    prepared = []
    endpoints = {}
    for record in admitted:
        observed = record.observed_at or now
        cached = endpoints.get(record.dataset)
        if cached is None or cached[1] != record.keep:
            cached = endpoints[record.dataset] = _endpoint(cursor, integration, record), record.keep
        endpoint_id = cached[0]
        if _counts_as_staged(record):
            admitted_count += 1
            if _content_changed(cursor, endpoint_id, record, secrets, prior, seen):
                content_changed = True
        source = guard_text(record.source_record, secrets) or "redacted"
        payload = guard(record.payload if record.payload is not None else {}, secrets) if record.state == "settled" else None
        prepared.append((endpoint_id, source, record, observed, payload))

    unique = Counter((endpoint, source) for endpoint, source, *_ in prepared)
    eligible = [
        (endpoint, source, record.dataset, observed, payload)
        for endpoint, source, record, observed, payload in prepared
        if record.snapshot and _counts_as_staged(record) and record.source_revision is None
        and record.observed_at is None and source == record.source_record and unique[endpoint, source] == 1
    ]
    decisions = capture.prepare(eligible) if capture else {}
    eligible_keys = {(item[0], item[1]) for item in eligible}
    for endpoint_id, source, record, observed, payload in prepared:
        marker, digest, fields = decisions.get((endpoint_id, source), ("", None, []))
        if capture and capture.mode != "off" and (endpoint_id, source) in eligible_keys and digest is None:
            digest = payload_hash(payload)
        changed = not capture or (endpoint_id, source) not in capture.verified
        fact_id = _insert_fact(
            cursor, endpoint_id, record, observed, secrets, source, payload, marker, fields, changed,
        )
        if fact_id and _counts_as_staged(record):
            staged += 1
            if marker == "ditto":
                capture.dittos += 1
            elif digest is not None:
                cursor.execute("""
                    UPDATE public.facts_record_current SET payload_hash = %s
                    WHERE endpoint_id = %s AND source_record = %s AND fact_id = %s
                """, (digest, endpoint_id, source, fact_id))
        touched[endpoint_id] = record
        if integration["key"] == "prism" and record.dataset == "prism_sensor" and record.state == "settled":
            point = payload
            if isinstance(point.get("value"), (int, float)):
                measurements.append({
                    "device": point["device"], "metric": point["field"].lower(),
                    "ts": observed.isoformat(), "value": point["value"],
                })
    if capture and capture.can_retire and complete_datasets:
        _retire_absent(
            cursor, integration, capture, prepared, complete_datasets, unique, present_sources,
        )
    if capture:
        capture.finish()
    if measurements:
        # The scanner name is the enrolled device identifier. Preserve the registry's
        # sensor and twin identities so Canopy can find the same measurements.
        cursor.execute("""
            INSERT INTO public.telemetry_measurement (sensor_id, metric, ts, twin_id, value)
            SELECT sensor.id, point.metric, point.ts, sensor.twin_id, point.value
            FROM jsonb_to_recordset(%s) AS point(device text, metric text, ts timestamptz, value double precision)
            JOIN public.registry_device AS device ON device.identifier = point.device
            JOIN public.registry_sensor AS sensor ON sensor.device_id = device.id AND sensor.key = point.metric
            ON CONFLICT DO NOTHING
        """, (Jsonb(measurements),))
    for endpoint_id, record in touched.items():
        cursor.execute("""
            UPDATE public.facts_endpoint AS endpoint
            SET latest_settled_fact_id = (
                SELECT id FROM public.facts_fact
                WHERE endpoint_id = endpoint.id AND state = 'settled' AND marker <> 'tombstone'
                ORDER BY observed_at DESC, id DESC
                LIMIT 1
            )
            WHERE endpoint.id = %s
        """, (endpoint_id,))
        _prune(cursor, endpoint_id, record)
    for endpoint_id, keys in seen.items():
        if set(prior.get(endpoint_id, {})) != keys:
            content_changed = True
    if isinstance(integration, dict):
        # Admitted rows are observations this poll described. Tuning treats a match as stored.
        integration["admitted_observations"] = admitted_count
        integration["content_changed"] = content_changed
    return staged


# Square and UniFi Home publish every site the credential returned. The configured
# label is not an intake list. UniFi's integration API site id is not the classic name
# stored on ``target_scope``.
_WIDE_INTAKE = frozenset({"square", "unifi_home"})


def _admits(integration, target_scope, record):
    """Whether this observation is inserted.

    Square and UniFi Home do not consult ``target_scope``. Passing the record's own
    declaration as the binding keeps the payload check and accepts a site the integration
    did not list. A Square location row is that location: its id and its declared site
    are the same identity.
    """
    attempt = record.dataset == "_attempt"
    if attempt or integration.get("key") not in _WIDE_INTAKE:
        return scope_allows(
            target_scope, record.scope, attempt=attempt, payload=record.payload,
        )
    if not scope_allows(record.scope or {}, record.scope, payload=record.payload):
        return False
    if integration.get("key") != "square" or record.dataset != "locations" or record.state != "settled":
        return True
    payload = record.payload if isinstance(record.payload, dict) else {}
    identity = payload.get("id")
    site = record.scope.get("site") if isinstance(record.scope, dict) else None
    return isinstance(identity, str) and bool(identity) and site == identity


def _counts_as_staged(record):
    """A data observation. Poll-attempt markers and failed facts are not one."""
    return record.dataset != "_attempt" and record.state == "settled"


def _content_changed(cursor, endpoint_id, record, secrets, prior, seen):
    """Whether this observation is not already the current one for its source record."""
    if record.source_revision is not None:
        revision = guard_text(record.source_revision, secrets)
        cursor.execute("""
            SELECT 1 FROM public.facts_fact
            WHERE endpoint_id = %s AND source_record = %s AND source_revision = %s
            LIMIT 1
        """, (endpoint_id, guard_text(record.source_record, secrets) or "redacted", revision))
        return cursor.fetchone() is None
    if endpoint_id not in prior:
        prior[endpoint_id] = _current_snapshots(cursor, endpoint_id)
    source = guard_text(record.source_record, secrets) or "redacted"
    seen.setdefault(endpoint_id, set()).add(source)
    payload = guard(record.payload if record.payload is not None else {}, secrets)
    previous = prior[endpoint_id].get(source, _MISSING)
    return previous is _MISSING or not _same_document(previous, payload)


def _current_snapshots(cursor, endpoint_id):
    """Latest settled payload of each source record that has no revision."""
    cursor.execute("""
        SELECT fact.source_record, fact.payload
        FROM public.facts_record_current AS current
        JOIN public.facts_fact AS fact ON fact.id = current.fact_id
        WHERE current.endpoint_id = %s
          AND fact.state = 'settled'
          AND fact.source_revision IS NULL
    """, (endpoint_id,))
    return {source: payload for source, payload in cursor.fetchall()}


def _same_document(stored, fresh):
    """Payload equality after a jsonb round trip. Key order is not a change."""
    return _plain(stored) == _plain(fresh)


def _plain(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


_MISSING = object()


def _endpoint(cursor, integration, record):
    cursor.execute("""
        INSERT INTO public.facts_endpoint
            (integration_key, dataset, org_node_id, rbac_domain, public, category, keep_snapshots)
        VALUES (%s, %s, %s, %s, %s, 'source', %s)
        ON CONFLICT (integration_key, dataset, org_node_id, rbac_domain)
        DO UPDATE SET public = EXCLUDED.public,
                      keep_snapshots = COALESCE(EXCLUDED.keep_snapshots, facts_endpoint.keep_snapshots)
        RETURNING id
    """, (
        integration["key"], record.dataset, integration["org_node_id"], integration["rbac_domain"],
        integration["public"], record.keep,
    ))
    return cursor.fetchone()[0]


def _retire_absent(cursor, integration, capture, prepared, complete_datasets, unique, present_sources):
    present = defaultdict(set)
    unsafe = set()
    for endpoint, source, record, _, _ in prepared:
        present[endpoint].add(source)
        if not record.snapshot or source != record.source_record or unique[endpoint, source] != 1:
            unsafe.add(record.dataset)
    carried = present_sources or {}
    cursor.execute("""
        SELECT id, dataset FROM public.facts_endpoint
        WHERE integration_key = %s AND dataset = ANY(%s) AND org_node_id = %s AND rbac_domain = %s
    """, (integration["key"], sorted(set(complete_datasets) - unsafe),
          integration["org_node_id"], integration["rbac_domain"]))
    for endpoint, dataset in cursor.fetchall():
        sources = set(present[endpoint])
        sources.update(str(source) for source in carried.get(dataset, ()))
        capture.retire(endpoint, sources)


def _insert_fact(cursor, endpoint_id, record, observed, secrets, source_record, payload, marker, fields, changed):
    source_revision = guard_text(record.source_revision, secrets) if record.source_revision is not None else None
    error_class = None if record.state == "settled" else guard_text(record.error_class, secrets) or "failed"
    columns = (
        endpoint_id, source_record, source_revision, observed, record.state,
        Jsonb(payload) if record.state == "settled" and not marker else None,
        error_class, marker, fields if not marker else [], changed,
    )
    if record.source_revision is None:
        cursor.execute("""
            INSERT INTO public.facts_fact
                (endpoint_id, source_record, source_revision, observed_at, state, payload, error_class, marker, clock_fields, is_change)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (endpoint_id, source_record, observed_at) WHERE source_revision IS NULL DO NOTHING
            RETURNING id
        """, columns)
    else:
        cursor.execute("""
            INSERT INTO public.facts_fact
                (endpoint_id, source_record, source_revision, observed_at, state, payload, error_class, marker, clock_fields, is_change)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (endpoint_id, source_record, source_revision) WHERE source_revision IS NOT NULL DO NOTHING
            RETURNING id
        """, columns)
    inserted = cursor.fetchone()
    return inserted[0] if inserted else None


def _prune(cursor, endpoint_id, record):
    if record.keep:
        _prune_where(cursor, endpoint_id, """
            fact.id NOT IN (
                SELECT id FROM public.facts_fact
                WHERE endpoint_id = %s AND state = 'settled'
                  AND marker <> 'tombstone' AND NOT retained_anchor
                ORDER BY observed_at DESC, id DESC LIMIT %s
            )
        """, (endpoint_id, record.keep))
    if record.prune_before is not None:
        _prune_where(cursor, endpoint_id, "fact.observed_at < %s", (record.prune_before,))


def _prune_where(cursor, endpoint_id, condition, params):
    # A full row can age out of the read grid while still supplying payloads
    # to younger observations. Retain that payload until its last ditto expires.
    cursor.execute(f"""
        WITH expired AS MATERIALIZED (
            SELECT fact.id,
                (fact.marker = '' AND fact.state = 'settled' AND (
                    SELECT following.marker FROM public.facts_fact following
                    WHERE following.endpoint_id = fact.endpoint_id AND following.source_record = fact.source_record
                      AND following.state = 'settled'
                      AND (following.observed_at, following.id) > (fact.observed_at, fact.id)
                    ORDER BY following.observed_at, following.id LIMIT 1
                ) IS NOT DISTINCT FROM 'ditto') AS needed
            FROM public.facts_fact fact
            JOIN public.facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
            WHERE fact.endpoint_id = %s AND fact.marker <> 'tombstone'
              AND fact.id IS DISTINCT FROM endpoint.latest_settled_fact_id
              AND NOT EXISTS (
                  SELECT FROM public.facts_record_current current
                  WHERE current.endpoint_id = fact.endpoint_id AND current.fact_id = fact.id
              )
              AND ({condition})
        ), retained AS (
            UPDATE public.facts_fact fact SET retained_anchor = true FROM expired
            WHERE fact.id = expired.id AND expired.needed AND NOT fact.retained_anchor
        )
        DELETE FROM public.facts_fact fact USING expired
        WHERE fact.id = expired.id AND NOT expired.needed
    """, (endpoint_id, *params))
