"""Stage one source record per fact. The newest settled fact of a dataset is the endpoint pointer.

``v_shared_facts.is_current`` is that one endpoint pointer. A dataset can hold many source records;
the current row of a record is its latest settled observation, held in ``facts_record_current`` and
exposed to Ask as ``v_shared_current_facts``. Token-like keys are stored as ``{"present": true}``.
"""
import logging
from collections import Counter, defaultdict

from psycopg.types.json import Jsonb

from apps.commondata.collector.capture import Capture, payload_hash
from apps.commondata.collector.project import guard, guard_text
from apps.commondata.collector.scope import scope_allows
from apps.commondata.collector.window import cutoff


def empty_dataset(dataset):
    return f"_empty.{dataset}"


class Record:
    """One staged observation.

    ``snapshot`` opts a stable source identity into comparison across polls.
    The default is append-only for events and records with uncertain identity.
    ``empty`` stores a successful empty response on a health-only endpoint.
    """

    def __init__(self, dataset, source_record, payload=None, *, state="settled", error_class=None,
                 source_revision=None, observed_at=None, keep=None, prune_before=None, scope=None, snapshot=False,
                 empty=False):
        self.dataset = dataset
        self.empty = empty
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
        from apps.commondata.collector.budget import note_record

        note_record(self)


    def __getattr__(self, name):
        if name == "payload" and "_spool" in self.__dict__:
            return self._spool.payload(self._construction_seq)
        raise AttributeError(name)

    def set_scope(self, scope):
        self.scope = scope
        if "_spool" in self.__dict__:
            self._spool.update_scope(self._construction_seq, scope)


class SelectedRecords:
    """Append selected records directly instead of collecting a poll-wide list."""

    def __init__(self, spool):
        self.spool = spool

    def append(self, record):
        self.spool.select(record._construction_seq)

    def extend(self, records):
        for record in records:
            self.append(record)


def record_batch():
    from apps.commondata.collector.budget import record_spool

    spool = record_spool()
    return SelectedRecords(spool) if spool else []


class Outcome:
    """What one poll read. ``cursor`` is non-secret bookkeeping. An empty cursor clears a
    completed sweep even when some of its reads failed. Other cursors require a settled run.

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
    ``refreshed_datasets`` names datasets whose unchanged rows were left in place.
    ``refreshed_sources`` is those source records. Settlement moves the latest fact's
    ``staged_at`` so Health, which reads ``facts_fact``, stays inside the cadence window,
    and moves ``facts_record_current.last_staged_at`` for those records. That is the column
    the ditto trigger writes, and the one the current view prefers. No history row is inserted.

    ``prune_before`` and ``prune_datasets`` age sources this cycle did not emit, once
    their observation is older than the cutoff. That includes the current fact. An
    empty enumeration still prunes those datasets. A source this cycle did emit keeps
    the per-record rule, which leaves its current fact in place.
    """

    def __init__(self, records=None, cursor=None, failed=False, error_class=None, secrets=None,
                 resume_after=None, rate_limit=None, complete_datasets=(), partial=False, present_sources=None,
                 refreshed_datasets=(), refreshed_sources=None, prune_before=None, prune_datasets=(),
                 budget_limited=False):
        from apps.commondata.collector.budget import record_spool

        spool = record_spool()
        if spool is None:
            self.records = list(records or [])
        elif records is not None and not isinstance(records, SelectedRecords):
            for record in records:
                spool.select(record._construction_seq)
        self.cursor = cursor
        self.failed = failed
        self.budget_limited = bool(budget_limited)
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
        self.refreshed_datasets = frozenset(str(dataset) for dataset in (refreshed_datasets or ()))
        self.refreshed_sources = {
            str(dataset): frozenset(str(source) for source in sources)
            for dataset, sources in (refreshed_sources or {}).items()
            if sources
        }
        self.prune_before = prune_before
        self.prune_datasets = frozenset(str(dataset) for dataset in (prune_datasets or ()))


def stage_records(cursor, integration, records, now, *, complete=True, complete_datasets=(), present_sources=None,
                  prune_before=None, prune_datasets=(), gate_counts=None, deferred_capture=None):
    """Insert admitted facts and point each touched endpoint at its newest settled fact.

    Visibility (org node, domain, public) is assigned here. A reader sees a fact only when
    that visibility admits them. Square and UniFi Home stage every returned row: an empty
    binding and a site binding are not intake cuts. A declared site still has to match the
    payload. A Square location's declared site has to be that location's id. Every other
    integration still drops a row whose upstream identity is outside ``target_scope``.

    Returns how many settled data observations this call inserted. ``_attempt`` rows and
    rows the unique key already held are not counted. A settled run stores that count so
    Health & Events does not infer staging from live table sizes.

    The caller can collect per-dataset staging and refusal counts in gate_counts.

    A complete capture is a ditto when every admitted observation emitted a Ditto
    marker and no source was retired.
    """
    records = list(records)
    secrets = integration.get("secrets") or []
    target_scope = integration.get("target_scope") or {}
    touched = {}
    staged = 0
    admitted_count = 0
    admitted = []
    for record in records:
        in_scope = _admits(integration, target_scope, record)
        if in_scope:
            admitted.append(record)
        if gate_counts is not None and _counts_as_staged(record):
            counts = gate_counts.setdefault(record.dataset, Counter())
            counts["returned"] += 1
            if not in_scope:
                counts["scope"] += 1
    # A scope drop means this batch is not the poll the caller described. A failed row
    # that did not opt into capture is an isolated fact: QuickBooks records a validation
    # fault per type and continues, and that fault does not make the finished lists incomplete.
    # A failed snapshot row does.
    complete = complete and len(admitted) == len(records) and all(
        record.state == "settled" or not record.snapshot for record in records
    )
    from apps.commondata.collector.catalog import admission_refusal

    threshold = cutoff(now)
    within_window = []
    for record in admitted:
        countable = _counts_as_staged(record)
        reason = admission_refusal(integration["key"], record, threshold) if countable else None
        if reason is None:
            within_window.append(record)
        elif gate_counts is not None:
            gate_counts[record.dataset][reason] += 1
    if len(within_window) != len(admitted):
        logging.getLogger("collector.retention").info(
            "Collector %s refused %d records at the record-date gate (cutoff %s)",
            integration["key"], len(admitted) - len(within_window), threshold.isoformat(),
        )
    admitted = within_window
    capture = None
    if any(record.snapshot for record in admitted) or (complete and complete_datasets):
        capture = Capture(
            cursor, integration, now, complete=complete, defer_write=deferred_capture is not None,
        )
    prepared = []
    endpoints = {}
    for record in admitted:
        observed = record.observed_at or now
        dataset = empty_dataset(record.dataset) if record.empty else record.dataset
        cached = endpoints.get(dataset)
        if cached is None or cached[1] != record.keep:
            cached = endpoints[dataset] = _endpoint(cursor, integration, record, dataset), record.keep
        endpoint_id = cached[0]
        if _counts_as_staged(record):
            admitted_count += 1
        source = guard_text(record.source_record, secrets) or "redacted"
        payload = record.payload if record.payload is not None else {}
        if integration["key"] == "github" and isinstance(payload, dict) and record.scope:
            payload = {**payload, "_collector_account": record.scope.get("account")}
        payload = guard(payload, secrets) if record.state == "settled" else None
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
        if (endpoint_id, source) in eligible_keys and digest is None:
            digest = payload_hash(payload)
        changed = not capture or (endpoint_id, source) not in capture.verified
        fact_id = _insert_fact(
            cursor, endpoint_id, record, observed, now, secrets, source, payload, marker, fields, changed,
        )
        if fact_id and _counts_as_staged(record):
            staged += 1
            if gate_counts is not None:
                gate_counts[record.dataset]["staged"] += 1
            if marker == "ditto":
                capture.dittos += 1
            elif digest is not None:
                cursor.execute("""
                    UPDATE public.facts_record_current SET payload_hash = %s
                    WHERE endpoint_id = %s AND source_record = %s AND fact_id = %s
                """, (digest, endpoint_id, source, fact_id))
        touched[endpoint_id] = record
    retired = 0
    if capture and capture.can_retire and complete_datasets:
        retired = _retire_absent(
            cursor, integration, capture, prepared, complete_datasets, unique, present_sources,
        )
    if capture:
        if deferred_capture is None:
            capture.finish()
        else:
            deferred_capture.append(capture)
    prune_datasets = tuple(prune_datasets) if prune_before is not None else ()
    prune_present = _prune_presence(records, prune_datasets) if prune_datasets else None
    _finish_endpoints(cursor, integration, touched, prune_present, prune_datasets, prune_before)
    if isinstance(integration, dict) and complete and (staged or retired) and (not capture or capture.complete):
        integration["ditto_capture"] = bool(
            capture and admitted_count and capture.dittos == admitted_count and not retired
        )
    return staged


def _finish_endpoints(cursor, integration, touched, prune_present, prune_datasets, prune_before):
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
    # Sources this cycle did not emit are not in ``touched``. Their current fact
    # would otherwise stay: prune refuses a row ``facts_record_current`` still
    # names, and an empty enumeration never reaches an endpoint at all.
    aged = False
    if prune_before is not None and prune_datasets:
        _prune_absent(cursor, integration, prune_present, prune_datasets, prune_before)
        aged = True
    if aged or any(record.keep or record.prune_before is not None for record in touched.values()):
        # The same batch that dropped an endpoint's expired facts drops the skip
        # credits measured against those facts. Another endpoint's remaining row
        # does not keep them. Refresh counts writes, Dittos, and credits together.
        from apps.commondata.collector.compression import retain_compression_window

        retain_compression_window(cursor, integration.get("key") if isinstance(integration, dict) else None)


# These collectors enumerate the credential's scope. The configured binding can
# describe one account or site within that scope; it is not an intake list.
# UniFi's integration API site id is not the classic name stored on ``target_scope``.
_WIDE_INTAKE = frozenset({"analytics", "github", "meta", "square", "unifi_home"})


def _admits(integration, target_scope, record):
    """Whether this observation is inserted.

    Wide-intake collectors do not consult ``target_scope`` as an intake list. Passing the
    record's own declaration as the binding keeps the payload check and accepts a site the
    integration did not list. A Square location row is that location: its id and its
    declared site are the same identity.
    """
    attempt = record.dataset == "_attempt"
    if attempt or integration.get("key") not in _WIDE_INTAKE:
        return scope_allows(
            target_scope, record.scope, attempt=attempt, payload=record.payload,
        )
    if not scope_allows(record.scope or {}, record.scope, payload=record.payload):
        return False
    # Answered-empty evidence is not a location row. Its payload has no location id.
    if (
        integration.get("key") != "square" or record.dataset != "locations"
        or record.state != "settled" or record.empty
    ):
        return True
    payload = record.payload if isinstance(record.payload, dict) else {}
    identity = payload.get("id")
    site = record.scope.get("site") if isinstance(record.scope, dict) else None
    return isinstance(identity, str) and bool(identity) and site == identity


def _counts_as_staged(record):
    """A data observation. Poll-attempt markers and failed facts are not one."""
    return record.dataset != "_attempt" and record.state == "settled" and not record.empty


def _endpoint(cursor, integration, record, dataset):
    cursor.execute("""
        INSERT INTO public.facts_endpoint
            (integration_key, dataset, org_node_id, rbac_domain, public, category, keep_snapshots)
        VALUES (%s, %s, %s, %s, %s, 'source', %s)
        ON CONFLICT (integration_key, dataset, org_node_id, rbac_domain)
        DO UPDATE SET public = EXCLUDED.public,
                      keep_snapshots = COALESCE(EXCLUDED.keep_snapshots, facts_endpoint.keep_snapshots)
        RETURNING id
    """, (
        integration["key"], dataset, integration["org_node_id"], integration["rbac_domain"],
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
    return _retire_present(cursor, integration, capture, complete_datasets, present_sources, present, unsafe)


def _retire_present(cursor, integration, capture, complete_datasets, present_sources, present, unsafe):
    carried = present_sources or {}
    cursor.execute("""
        SELECT id, dataset FROM public.facts_endpoint
        WHERE integration_key = %s AND dataset = ANY(%s) AND org_node_id = %s AND rbac_domain = %s
    """, (integration["key"], sorted(set(complete_datasets) - unsafe),
          integration["org_node_id"], integration["rbac_domain"]))
    retired = 0
    for endpoint, dataset in cursor.fetchall():
        sources = set(present[endpoint])
        sources.update(str(source) for source in carried.get(dataset, ()))
        capture.retire(endpoint, sources)
        retired += cursor.rowcount
    return retired


def _insert_fact(cursor, endpoint_id, record, observed, captured, secrets, source_record, payload, marker, fields, changed):
    source_revision = guard_text(record.source_revision, secrets) if record.source_revision is not None else None
    error_class = None if record.state == "settled" else guard_text(record.error_class, secrets) or "failed"
    columns = (
        endpoint_id, source_record, source_revision, observed, captured, record.state,
        Jsonb(payload) if record.state == "settled" and not marker else None,
        error_class, marker, fields if not marker else [], changed,
    )
    if record.source_revision is None:
        cursor.execute("""
            INSERT INTO public.facts_fact
                (endpoint_id, source_record, source_revision, observed_at, captured_at, state, payload, error_class, marker, clock_fields, is_change)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (endpoint_id, source_record, observed_at) WHERE source_revision IS NULL DO NOTHING
            RETURNING id
        """, columns)
    else:
        cursor.execute("""
            INSERT INTO public.facts_fact
                (endpoint_id, source_record, source_revision, observed_at, captured_at, state, payload, error_class, marker, clock_fields, is_change)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (endpoint_id, source_record, source_revision) WHERE source_revision IS NOT NULL DO NOTHING
            RETURNING id
        """, columns)
    inserted = cursor.fetchone()
    return inserted[0] if inserted else None


def retained_observation_sql(fact="fact", endpoint="endpoint"):
    """Observations ``_prune_where`` kept, and only those.

    Prune deletes a settled data fact that fell outside the endpoint's keep or
    age rule, unless an exemption holds the row. A full row held only so a
    later Ditto can be rebuilt is marked ``retained_anchor`` and leaves this
    set. A current pointer stays in it: being the row a read points at does
    not mean the fact fell outside the rule. Tombstones, failures, and
    poll-attempt endpoints are not observations.
    """
    return f"""
        {endpoint}.dataset <> '_attempt'
        AND {fact}.state = 'settled'
        AND {fact}.marker IN ('', 'ditto')
        AND NOT {fact}.retained_anchor
    """


def _prune_presence(records, datasets):
    datasets = frozenset(str(dataset) for dataset in datasets)
    present = defaultdict(set)
    for record in records:
        if record.dataset in datasets and not record.empty:
            present[record.dataset].add(str(record.source_record))
    return present


def _prune_absent(cursor, integration, present, datasets, prune_before):
    """Delete aged facts for sources this cycle did not emit."""
    datasets = frozenset(str(dataset) for dataset in datasets)
    cursor.execute("""
        SELECT id, dataset FROM public.facts_endpoint
        WHERE integration_key = %s AND dataset = ANY(%s)
          AND org_node_id = %s AND rbac_domain = %s
    """, (
        integration["key"], sorted(datasets), integration["org_node_id"], integration["rbac_domain"],
    ))
    for endpoint_id, dataset in cursor.fetchall():
        _prune_absent_endpoint(cursor, endpoint_id, sorted(present.get(dataset, ())), prune_before)


# A fact of a source this cycle did not emit, older than the cutoff, unless the
# next settled row is a ditto that is itself still inside the window.
_ABSENT_DOOMED = """
    fact.endpoint_id = %s
    AND fact.observed_at < %s
    AND NOT (fact.source_record = ANY(%s::text[]))
    AND NOT COALESCE((
        SELECT following.marker = 'ditto' AND following.observed_at >= %s
        FROM public.facts_fact AS following
        WHERE following.endpoint_id = fact.endpoint_id
          AND following.source_record = fact.source_record
          AND following.state = 'settled'
          AND (following.observed_at, following.id) > (fact.observed_at, fact.id)
        ORDER BY following.observed_at, following.id
        LIMIT 1
    ), false)
"""


def _prune_absent_endpoint(cursor, endpoint_id, present, prune_before):
    doomed = (endpoint_id, prune_before, present, prune_before)
    # The endpoint pointer has no ON DELETE action. Move it off a row this
    # statement is about to remove before the delete runs.
    cursor.execute(f"""
        UPDATE public.facts_endpoint AS endpoint
        SET latest_settled_fact_id = (
            SELECT keeper.id
            FROM public.facts_fact AS keeper
            WHERE keeper.endpoint_id = endpoint.id
              AND keeper.state = 'settled'
              AND keeper.marker <> 'tombstone'
              AND NOT EXISTS (
                  SELECT 1 FROM public.facts_fact AS fact
                  WHERE fact.id = keeper.id AND ({_ABSENT_DOOMED})
              )
            ORDER BY keeper.observed_at DESC, keeper.id DESC
            LIMIT 1
        )
        WHERE endpoint.id = %s
          AND endpoint.latest_settled_fact_id IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM public.facts_fact AS fact
              WHERE fact.id = endpoint.latest_settled_fact_id AND ({_ABSENT_DOOMED})
          )
    """, (*doomed, endpoint_id, *doomed))
    cursor.execute(f"""
        DELETE FROM public.facts_fact AS fact
        WHERE {_ABSENT_DOOMED}
    """, doomed)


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
