"""Collector-only declaration conformance measurement and flag reconciliation.

This detector measures absence and collapse. Presence cannot establish that a
path identifies the semantically correct field. Evidence contains field names,
counts and sampling basis, with no source payload values or identifiers.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from functools import cache
from hashlib import sha256
import json
import logging
import os

from django.db import transaction
from psycopg.types.json import Jsonb

from .catalog import RECORD_DATES, _record_date_payload, datasets, record_date_paths
from .conformance_issues import CREDENTIAL_ENV, IssueSink
from .declarations import declaration_findings, field_minimum, payload_shapes
from .errors import BudgetExhausted, PollError

LOGGER = logging.getLogger("collector.conformance")
SAMPLE_LIMIT = 200
INTERVAL = timedelta(days=1)


@cache
def declarations():
    from apps.moab.services import staged_projection_paths

    shapes = payload_shapes()
    projections = staged_projection_paths(shapes)
    version = sha256(json.dumps(
        [shapes, RECORD_DATES, sorted(projections.items()), field_minimum(),
         {key: sorted(names) for key, names in datasets().items()}],
        sort_keys=True,
    ).encode()).hexdigest()
    return shapes, projections, version


def _values(value, parts):
    if not parts:
        yield value
        return
    name, *rest = parts
    key = name
    while key.endswith("[]"):
        key = key.removesuffix("[]")
    if key:
        value = value.get(key) if isinstance(value, dict) else None
    suffix = name[len(key):]
    values = [value]
    for _ in range(len(suffix) // 2):
        values = [item for seq in values if isinstance(seq, list) for item in seq]
    for item in values:
        yield from _values(item, rest)


def _present(payload, path):
    return any(value is not None and value != "" for value in _values(payload, path.split(".")))


def _presence(samples, paths):
    return sum(any(_present(payload, path) for path in paths) for payload in samples)


def classify(measurement):
    """Only a uniquely evidenced, casing-only path substitution is a correction."""
    path = measurement.get("paths", ())
    alternatives = measurement.get("case_only_alternatives", ())
    if len(path) == len(alternatives) == 1 and path[0] != alternatives[0]:
        if path[0].casefold() == alternatives[0].casefold():
            return "correction"
    return "decision"


def measure(integration, dataset, shape, projection, samples, gate=None):
    """Yield a measurement per evaluated defect. A None value proves recovery."""
    findings = dict(declaration_findings(integration, dataset, shape, projection))
    for defect, evidence in findings.items():
        if defect.startswith("projection-path:") and not shape["paths_truncated"]:
            paths = evidence["paths"]
            if len(paths) == 1:
                evidence["case_only_alternatives"] = [
                    path for path, (seen, nulls, _) in shape["fields"].items()
                    if path.casefold() == paths[0].casefold() and seen - nulls == shape["sampled"]
                ]
    if gate is not None:
        refused = refusal_measurement(gate)
        yield "gate-clock", refused | {"paths": record_date_paths(integration, dataset)} if refused else None
    if samples:
        paths = record_date_paths(integration, dataset)
        if paths:
            unwrapped = [_record_date_payload(integration, dataset, payload, paths) for payload in samples]
            present = _presence(unwrapped, paths)
            yield "clock", _sample_evidence(paths, present, len(samples), "any presence") if not present else None
        if shape is not None:
            yield "incomplete-declaration", None
            for path, (observed, nulls, _) in shape["fields"].items():
                if observed > nulls:
                    present = sum(any(value is not None for value in _values(payload, path.split(".")))
                                  for payload in samples)
                    yield f"shape-path:{path}", (
                        _sample_evidence((path,), present, len(samples), "any presence") | {
                            "inventory_present": observed - nulls, "inventory_sampled": shape["sampled"],
                        }
                        if not present else None
                    )
        expectations = field_minimum().get(integration, {}).get(dataset, {})
        for name, paths in projection.items():
            defect = f"projection-path:{name}"
            present = _presence(samples, paths)
            expected = expectations.get(name, {}).get("minimum_presence", 1.0)
            if defect in findings:
                if present / len(samples) < expected:
                    findings[defect]["current_sampled"] = len(samples)
                    findings[defect]["current_present"] = present
                    continue
                del findings[defect]
            yield defect, _sample_evidence(paths, present, len(samples), expected) if present / len(samples) < expected else None
    yield from findings.items()


def _sample_evidence(paths, present, sampled, expectation):
    return {
        "paths": paths, "present": present, "sampled": sampled,
        "presence": present / sampled, "expectation": expectation,
        "basis": "evenly spaced current records ordered by staging time",
    }


def refusal_measurement(gate):
    returned = gate["returned"]
    if not returned or not (gate["declaration"] or gate["invalid-clock"]):
        return None
    return {
        **gate,
        **{f"{key}_share": gate[key] / returned for key in ("staged", "refused", "scope", "policy", "declaration", "invalid-clock")},
    }


def read_gate(cursor, now):
    """Catch each newly completed refusal, even if a subsequent capture was healthy."""
    cursor.execute("""
        SELECT run.integration_key, item.key, run.id, run.finished_at, run.outcome,
               item.value::text
        FROM public.collector_run run
        CROSS JOIN LATERAL jsonb_each(run.dataset_gate) item
        WHERE run.dataset_gate IS NOT NULL AND NOT run.conformance_measured AND run.finished_at <= %s
        ORDER BY run.finished_at, run.id
    """, (now,))
    measured = {}
    processed = set()
    rejected = set()
    for integration, dataset, run_id, finished, outcome, raw in cursor.fetchall():
        processed.add(run_id)
        counts = json.loads(raw)
        key = integration, dataset
        evidence = counts | {"run_id": run_id, "finished_at": finished.isoformat()}
        if counts["declaration"] or counts["invalid-clock"]:
            measured[key] = evidence
            rejected.add(key)
        elif key not in rejected and outcome == "settled" and counts.get("complete") and counts["returned"] > counts["scope"]:
            measured[key] = evidence
    # A clean capture can follow a defect within the same daily window. The
    # defect still files, and the next pass can use that later capture to close it.
    cursor.execute("""
        SELECT integration_key, dataset, measurement->>'finished_at'
        FROM public.collector_conformance_flag
        WHERE defect = 'gate-clock' AND closed_at IS NULL
    """)
    for integration, dataset, last_refusal in cursor.fetchall():
        key = integration, dataset
        if key in measured:
            continue
        cursor.execute("""
            SELECT run.id, run.finished_at, (run.dataset_gate -> %s)::text
            FROM public.collector_run run
            WHERE run.dataset_gate IS NOT NULL AND run.integration_key = %s AND run.outcome = 'settled'
              AND run.finished_at > %s AND run.finished_at <= %s
              AND (run.dataset_gate -> %s) @> '{"complete": true, "declaration": 0, "invalid-clock": 0}'
              AND (run.dataset_gate -> %s ->> 'returned')::int > (run.dataset_gate -> %s ->> 'scope')::int
            ORDER BY run.finished_at DESC, run.id DESC LIMIT 1
        """, (dataset, integration, datetime.fromisoformat(last_refusal), now, dataset, dataset, dataset))
        recovered = cursor.fetchone()
        if recovered:
            run_id, finished, raw = recovered
            measured[key] = json.loads(raw) | {"run_id": run_id, "finished_at": finished.isoformat()}

    if processed:
        cursor.execute("UPDATE public.collector_run SET conformance_measured = true WHERE id = ANY(%s)",
                       (list(processed),))
    return measured


def sample_currents(cursor, integration, names):
    cursor.execute("""
        WITH ranked AS (
            SELECT c.endpoint_id, c.fact_id, e.dataset,
                   row_number() OVER (PARTITION BY e.dataset ORDER BY c.last_staged_at NULLS FIRST, c.fact_id) AS position,
                   count(*) OVER (PARTITION BY e.dataset) AS total
            FROM public.facts_endpoint e
            JOIN public.facts_record_current c ON c.endpoint_id = e.id
            WHERE e.integration_key = %s AND e.category = 'source' AND e.dataset = ANY(%s)
        )
        SELECT ranked.dataset, f.payload::text
        FROM ranked JOIN public.facts_fact f ON f.id = ranked.fact_id
        WHERE ranked.total <= %s OR (ranked.position - 1) %% ((ranked.total + %s - 1) / %s) = 0
    """, (integration, sorted(names), SAMPLE_LIMIT, SAMPLE_LIMIT, SAMPLE_LIMIT))
    samples = defaultdict(list)
    for dataset, payload in cursor.fetchall():
        samples[dataset].append(json.loads(payload) if payload is not None else None)
    return samples


def record_flag(cursor, integration, dataset, defect, evidence, now):
    key = integration, dataset, defect
    if evidence is None:
        cursor.execute("""
            UPDATE public.collector_conformance_flag
            SET closed_at = %s, measured_at = %s, issue_pending = true,
                measurement = measurement || jsonb_build_object('conforming_remeasurement_at', %s::timestamptz)
            WHERE (integration_key, dataset, defect) = (%s, %s, %s) AND closed_at IS NULL
        """, (now, now, now, *key))
        return
    cursor.execute("""
        INSERT INTO public.collector_conformance_flag
            (integration_key, dataset, defect, classification, measurement, measured_at, opened_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (integration_key, dataset, defect) DO UPDATE SET
            classification = EXCLUDED.classification, measurement = EXCLUDED.measurement,
            measured_at = EXCLUDED.measured_at, closed_at = NULL, issue_pending = true,
            opened_at = CASE WHEN collector_conformance_flag.closed_at IS NULL
                THEN collector_conformance_flag.opened_at ELSE EXCLUDED.opened_at END
    """, (*key, classify(evidence), Jsonb(evidence), now, now))


def _measure_due(connection, now):
    shapes, projections, version = declarations()
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute("SELECT measured_at, declaration_version FROM public.collector_conformance_pass")
        previous = cursor.fetchone()
        if previous and previous[1] == version and previous[0] + INTERVAL > now:
            return
        gates = read_gate(cursor, now)
        cursor.execute("""
            SELECT integration_key, dataset, defect FROM public.collector_conformance_flag
            WHERE closed_at IS NULL AND defect LIKE 'projection-path:%%'
        """)
        previous_projections = defaultdict(set)
        for key, dataset, defect in cursor.fetchall():
            previous_projections[key, dataset].add(defect.removeprefix("projection-path:"))
        for integration, names in sorted(datasets().items()):
            samples = sample_currents(cursor, integration, names)
            for dataset in sorted(names):
                shape = shapes.get(integration, {}).get(dataset)
                projection = projections.get((integration, dataset), {})
                records = samples.get(dataset, ())
                if records:
                    if not record_date_paths(integration, dataset):
                        record_flag(cursor, integration, dataset, "clock", None, now)
                    for removed in previous_projections[integration, dataset] - projection.keys():
                        record_flag(cursor, integration, dataset, f"projection-path:{removed}", None, now)
                for defect, evidence in measure(integration, dataset, shape, projection, records, gates.get((integration, dataset))):
                    record_flag(cursor, integration, dataset, defect, evidence, now)
        cursor.execute("""
            INSERT INTO public.collector_conformance_pass (measured_at, declaration_version)
            VALUES (%s, %s)
            ON CONFLICT (singleton) DO UPDATE SET
                measured_at = EXCLUDED.measured_at, declaration_version = EXCLUDED.declaration_version
        """, (now, version))
        LOGGER.info("Declaration conformance health: %s", health_state(cursor))


def health_state(cursor):
    cursor.execute("""
        SELECT count(*) FILTER (WHERE closed_at IS NULL),
               count(*) FILTER (WHERE closed_at IS NULL AND issue_pending)
        FROM public.collector_conformance_flag
    """)
    opened, pending = cursor.fetchone()
    return {"open_flags": opened, "open_flags_pending_filing": pending}


def sync_issues(connection, sink):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT integration_key, dataset, defect, classification, measurement::text, issue_number,
                   closed_at IS NOT NULL
            FROM public.collector_conformance_flag WHERE issue_pending
            ORDER BY measured_at, integration_key, dataset, defect LIMIT 5
        """)
        pending = cursor.fetchall()
        for integration, dataset, defect, classification, raw, number, closed in pending:
            try:
                number = sink.sync(integration, dataset, defect, classification, json.loads(raw),
                                   number=number, closed=closed)
            except (PollError, BudgetExhausted):
                LOGGER.warning("Declaration conformance issue synchronization deferred")
                break
            cursor.execute("""
                UPDATE public.collector_conformance_flag SET issue_number = %s, issue_pending = false
                WHERE (integration_key, dataset, defect) = (%s, %s, %s)
            """, (number, integration, dataset, defect))


def run(connection, now):
    """Called under the collector's housekeeping lock."""
    _measure_due(connection, now)
    credential = os.environ.get(CREDENTIAL_ENV)
    if credential:
        sync_issues(connection, IssueSink(credential))
