"""Stage one source record per fact. The newest settled fact of a dataset is the endpoint pointer.

``v_shared_facts.is_current`` is that one endpoint pointer. A dataset can hold many source records;
the current row of a record is its latest settled observation, held in ``facts_record_current`` and
exposed to Ask as ``v_shared_current_facts``. Token-like keys are stored as ``{"present": true}``.
"""
from psycopg.types.json import Jsonb

from apps.commondata.collector.project import guard, guard_text
from apps.commondata.collector.scope import scope_allows


class Record:
    """One staged observation. ``payload`` is required when ``state`` is settled and forbidden when it is failed."""

    def __init__(self, dataset, source_record, payload=None, *, state="settled", error_class=None,
                 source_revision=None, observed_at=None, keep=None, prune_before=None, scope=None):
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


class Outcome:
    """What one poll read. ``cursor`` is non-secret bookkeeping and is stored only after a settled run.

    ``secrets`` are credentials the poller obtained while it ran (a bearer token, a session cookie).
    They stay in memory and join the persistence guard. They are not stored.

    ``resume_after`` is seconds a settled poll still wants to wait before the next cycle, so a
    sweep that stopped at the rate-limit window comes back when that window opens. It is not a
    failure and it does not start a throttle streak. ``rate_limit`` is the last response's
    Limit / Remaining / Reset snapshot.
    """

    def __init__(self, records=None, cursor=None, failed=False, error_class=None, secrets=None,
                 resume_after=None, rate_limit=None):
        self.records = list(records or [])
        self.cursor = cursor
        self.failed = failed
        self.error_class = error_class
        self.secrets = [secret for secret in (secrets or []) if isinstance(secret, str) and secret.strip()]
        self.resume_after = resume_after
        self.rate_limit = rate_limit


def stage_records(cursor, integration, records, now):
    """Insert admitted facts and point each touched endpoint at its newest settled fact.

    Visibility (org node, domain, public) is assigned here. A reader sees a fact only when
    that visibility admits them. Square and UniFi Home stage every returned row: an empty
    binding and a site binding are not intake cuts. A declared site still has to match the
    payload. A Square location's declared site has to be that location's id. Every other
    integration still drops a row whose upstream identity is outside ``target_scope``.

    Returns how many settled data observations this call inserted. ``_attempt`` rows and
    rows the unique key already held are not counted. A settled run stores that count so
    Health & Events does not infer staging from live table sizes.
    """
    secrets = integration.get("secrets") or []
    target_scope = integration.get("target_scope") or {}
    touched = {}
    staged = 0
    measurements = []
    for record in records:
        if not _admits(integration, target_scope, record):
            continue
        observed = record.observed_at or now
        endpoint_id = _endpoint(cursor, integration, record)
        if _insert_fact(cursor, endpoint_id, record, observed, secrets) and _counts_as_staged(record):
            staged += 1
        touched[endpoint_id] = record
        if integration["key"] == "prism" and record.dataset == "prism_sensor" and record.state == "settled":
            point = guard(record.payload, secrets)
            if isinstance(point.get("value"), (int, float)):
                measurements.append({
                    "device": point["device"], "metric": point["field"].lower(),
                    "ts": observed.isoformat(), "value": point["value"],
                })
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
                WHERE endpoint_id = endpoint.id AND state = 'settled'
                ORDER BY observed_at DESC, id DESC
                LIMIT 1
            )
            WHERE endpoint.id = %s
        """, (endpoint_id,))
        _prune(cursor, endpoint_id, record)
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


def _insert_fact(cursor, endpoint_id, record, observed, secrets):
    source_record = guard_text(record.source_record, secrets) or "redacted"
    source_revision = guard_text(record.source_revision, secrets) if record.source_revision is not None else None
    if record.state == "settled":
        payload, error_class = Jsonb(guard(record.payload if record.payload is not None else {}, secrets)), None
    else:
        payload, error_class = None, guard_text(record.error_class, secrets) or "failed"
    columns = (endpoint_id, source_record, source_revision, observed, record.state, payload, error_class)
    if record.source_revision is None:
        cursor.execute("""
            INSERT INTO public.facts_fact
                (endpoint_id, source_record, source_revision, observed_at, state, payload, error_class)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (endpoint_id, source_record, observed_at) WHERE source_revision IS NULL DO NOTHING
            RETURNING id
        """, columns)
    else:
        cursor.execute("""
            INSERT INTO public.facts_fact
                (endpoint_id, source_record, source_revision, observed_at, state, payload, error_class)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (endpoint_id, source_record, source_revision) WHERE source_revision IS NOT NULL DO NOTHING
            RETURNING id
        """, columns)
    return cursor.fetchone() is not None


def _prune(cursor, endpoint_id, record):
    pointer = "(SELECT latest_settled_fact_id FROM public.facts_endpoint WHERE id = %s)"
    # Ask's per-source-record current pointers (facts_record_current) must stay; the FK
    # would refuse the delete, and those rows are what moab_staged_facts reads.
    current = "(SELECT fact_id FROM public.facts_record_current WHERE endpoint_id = %s)"
    if record.keep:
        cursor.execute(f"""
            DELETE FROM public.facts_fact
            WHERE endpoint_id = %s
              AND id IS DISTINCT FROM {pointer}
              AND id NOT IN {current}
              AND id NOT IN (
                  SELECT id FROM public.facts_fact
                  WHERE endpoint_id = %s AND state = 'settled'
                  ORDER BY observed_at DESC, id DESC
                  LIMIT %s
              )
        """, (endpoint_id, endpoint_id, endpoint_id, endpoint_id, record.keep))
    if record.prune_before is not None:
        cursor.execute(f"""
            DELETE FROM public.facts_fact
            WHERE endpoint_id = %s
              AND observed_at < %s
              AND id IS DISTINCT FROM {pointer}
              AND id NOT IN {current}
        """, (endpoint_id, record.prune_before, endpoint_id, endpoint_id))
