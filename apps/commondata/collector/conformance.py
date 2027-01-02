"""Collector-only declaration conformance measurement and flag reconciliation.

The declaration checks diagnose inventory and admission faults. Daily staged
observations detect changes to offerings. Evidence records paths and counts
without copying payload values or record identifiers.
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
    return any(value not in (None, "", [], {}) for value in _values(payload, path.split(".")))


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


def sample_currents(cursor, integration, names=None, *, since=None, until=None):
    cursor.execute("""
        WITH ranked AS (
            SELECT c.fact_id, c.last_seen, e.dataset,
                   row_number() OVER (PARTITION BY e.dataset ORDER BY c.last_staged_at NULLS FIRST, c.fact_id) AS position,
                   count(*) OVER (PARTITION BY e.dataset) AS total
            FROM public.facts_endpoint e
            JOIN public.facts_record_current c ON c.endpoint_id = e.id
            WHERE e.integration_key = %s AND e.category = 'source'
              AND left(e.dataset, 1) <> '_'
              AND (%s::text[] IS NULL OR e.dataset = ANY(%s))
              AND (%s::timestamptz IS NULL OR c.last_staged_at > %s)
              AND (%s::timestamptz IS NULL OR c.last_staged_at <= %s)
        )
        SELECT ranked.dataset, public.facts_at(f.payload, f.clock_fields, ranked.last_seen)::text
        FROM ranked JOIN public.facts_fact f ON f.id = ranked.fact_id
        WHERE ranked.total <= %s OR (ranked.position - 1) %% ((ranked.total + %s - 1) / %s) = 0
    """, (integration, names, names, since, since, until, until, SAMPLE_LIMIT, SAMPLE_LIMIT, SAMPLE_LIMIT))
    samples = defaultdict(list)
    for dataset, payload in cursor.fetchall():
        samples[dataset].append(json.loads(payload) if payload is not None else None)
    return samples


def record_flag(cursor, integration, dataset, defect, evidence, now, *, classification=None):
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
            issue_number = CASE WHEN EXCLUDED.classification = 'widening'
                AND collector_conformance_flag.closed_at IS NOT NULL
                THEN NULL ELSE collector_conformance_flag.issue_number END,
            opened_at = CASE WHEN collector_conformance_flag.closed_at IS NULL
                THEN collector_conformance_flag.opened_at ELSE EXCLUDED.opened_at END
    """, (*key, classification or classify(evidence), Jsonb(evidence), now, now))


def _staged_paths(value, prefix=""):
    if isinstance(value, dict):
        for key, child in value.items():
            # Path syntax has no escape for literal dots or array brackets.
            if key and not any(char in key for char in ".[]\r\n<>"):
                yield from _staged_paths(child, f"{prefix}.{key}" if prefix else key)
    elif isinstance(value, list):
        for child in value:
            yield from _staged_paths(child, prefix + "[]")
    elif prefix and value is not None and value != "":
        yield prefix


def _capture_windows(cursor, since, now):
    cursor.execute("""
        SELECT run.integration_key, item.key, run.outcome, item.value::text
        FROM public.collector_run run
        CROSS JOIN LATERAL jsonb_each(run.dataset_gate) item
        WHERE run.dataset_gate IS NOT NULL
          AND run.finished_at > %s AND run.finished_at <= %s AND run.started_at > %s
    """, (since, now, since))
    windows = defaultdict(list)
    for integration, dataset, outcome, counts in cursor.fetchall():
        counts = json.loads(counts)
        windows[integration, dataset].append((outcome, counts))
    return windows


def _population(cursor, integration, dataset, target, paths, present, sampled, history, now):
    """Two consecutive daily samples with at least half populated establish an offering.

    Three daily observations of zero, spanning at least 48 hours, confirm loss.
    An unobserved or sparsely populated window cannot advance either streak.
    """
    state = history.get(target)
    if state is None:
        if not present or 2 * present < sampled:
            return
        state = history[target] = {}
    defect = f"narrowing:{target}"
    if present is None or present > 0:
        state.pop("absent_since", None)
        state.pop("absent_windows", None)
        if not state.get("established"):
            if present and 2 * present >= sampled:
                observations = state.setdefault("populated_windows", [])
                observations.append({"at": now.isoformat(), "present": present, "sampled": sampled})
                if len(observations) >= 2:
                    state["established"] = state.pop("populated_windows")
            else:
                state.pop("populated_windows", None)
        if present and state.pop("broken", False):
            record_flag(cursor, integration, dataset, defect, None, now)
        if not state.get("established") and not state.get("populated_windows"):
            history.pop(target)
        return
    if not state.get("established"):
        history.pop(target)
        return
    if state.get("broken"):
        return
    first = state.setdefault("absent_since", now.isoformat())
    count = state["absent_windows"] = state.get("absent_windows", 0) + 1
    if count >= 3 and now - datetime.fromisoformat(first) >= 2 * INTERVAL:
        record_flag(cursor, integration, dataset, defect, {
            "paths": paths, "prior_population": state["established"], "absent_since": first,
            "absent_windows": count, "absent_through": now.isoformat(), "sampled": sampled, "present": 0,
            "basis": "daily staged samples and completed collector dataset captures",
        }, now, classification="broken-api")
        state["broken"] = True


def _measure_offerings(cursor, now, since, shapes, projections, history):
    windows = _capture_windows(cursor, since, now)
    catalog = datasets()
    cursor.execute("""
        SELECT integration_key, dataset, defect FROM public.collector_conformance_flag
        WHERE classification = 'widening' AND closed_at IS NULL
    """)
    open_widenings = set(cursor.fetchall())
    for integration, names in catalog.items():
        samples = sample_currents(cursor, integration, since=since, until=now)
        integration_history = history.setdefault(integration, {})
        for dataset, records in samples.items():
            shape = shapes.get(integration, {}).get(dataset)
            known = set(shape["fields"]) if shape else set()
            known.update(record_date_paths(integration, dataset))
            for paths in projections.get((integration, dataset), {}).values():
                known.update(paths)
            if dataset not in names:
                additions = {"widening:endpoint": {"sampled": len(records)}}
            elif shape and not shape["paths_truncated"]:
                observed = {path for payload in records for path in _staged_paths(payload)}
                additions = {f"widening:field:{path}": {"paths": [path]} for path in observed - known}
            else:
                additions = {}
            for defect, evidence in sorted(additions.items()):
                if (integration, dataset, defect) not in open_widenings:
                    record_flag(cursor, integration, dataset, defect,
                                evidence | {"event_started_at": now.isoformat()}, now, classification="widening")
        for dataset in sorted(names):
            shape = shapes.get(integration, {}).get(dataset)
            state = integration_history.setdefault(dataset, {})
            attempts = windows.get((integration, dataset), ())
            clean = bool(attempts) and all(
                outcome == "settled" and counts["complete"] and not counts["refused"]
                for outcome, counts in attempts
            )
            records = samples.get(dataset, ())
            endpoint_present = None
            if clean and records and any(counts["staged"] for _, counts in attempts):
                endpoint_present = len(records)
            elif clean and all(not counts["returned"] for _, counts in attempts):
                endpoint_present = 0
            _population(cursor, integration, dataset, "endpoint", (), endpoint_present,
                        len(records), state, now)
            # An empty endpoint advances only endpoint loss. An absent field
            # requires a fresh populated dataset and a clean admission window.
            paths_by_target = {f"field:{path}": (path,) for path in (shape or {}).get("fields", {})}
            paths_by_target.update({
                f"projection:{name}": tuple(paths)
                for name, paths in projections.get((integration, dataset), {}).items()
                if not (len(paths) == 1 and f"field:{paths[0]}" in paths_by_target)
            })
            clocks = record_date_paths(integration, dataset)
            if clocks and not all(f"field:{path}" in paths_by_target for path in clocks):
                paths_by_target["clock"] = clocks
            for target, paths in paths_by_target.items():
                payloads = records
                if target == "clock":
                    payloads = [_record_date_payload(integration, dataset, payload, paths) for payload in records]
                present = _presence(payloads, paths) if endpoint_present else None
                _population(cursor, integration, dataset, target, paths, present, len(records), state, now)

    for integration, dataset, defect in sorted(open_widenings):
        shape = shapes.get(integration, {}).get(dataset)
        declared = (dataset in catalog.get(integration, ()) if defect == "widening:endpoint"
                    else shape and defect.removeprefix("widening:field:") in shape["fields"])
        if declared:
            record_flag(cursor, integration, dataset, defect, None, now)


def _measure_due(connection, now):
    shapes, projections, version = declarations()
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute("""
            SELECT measured_at, declaration_version, offering_history::text, offering_measured_at
            FROM public.collector_conformance_pass
        """)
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
            samples = sample_currents(cursor, integration, sorted(names))
            for dataset in sorted(names):
                shape = shapes.get(integration, {}).get(dataset)
                projection = projections.get((integration, dataset), {})
                records = samples.get(dataset, ())
                if records:
                    if not record_date_paths(integration, dataset):
                        record_flag(cursor, integration, dataset, "clock", None, now)
                    for removed in previous_projections[integration, dataset] - projection.keys():
                        record_flag(cursor, integration, dataset, f"projection-path:{removed}", None, now)
                static = dict(declaration_findings(integration, dataset, shape, projection))
                for defect, evidence in measure(integration, dataset, shape, projection, records, gates.get((integration, dataset))):
                    if defect in static or defect in {"gate-clock", "incomplete-declaration"} or evidence is None:
                        record_flag(cursor, integration, dataset, defect, evidence, now)
        history = json.loads(previous[2]) if previous else {}
        offering_at = previous[3] if previous else None
        if offering_at is None or now - offering_at >= INTERVAL:
            if offering_at and now - offering_at >= 2 * INTERVAL:
                # A missed daily window breaks continuity even if a later poll succeeds.
                for integration_state in history.values():
                    for dataset_state in integration_state.values():
                        for state in dataset_state.values():
                            state.pop("absent_since", None)
                            state.pop("absent_windows", None)
                            state.pop("populated_windows", None)
            _measure_offerings(cursor, now, max(offering_at or now - INTERVAL, now - INTERVAL),
                               shapes, projections, history)
            offering_at = now
        cursor.execute("""
            INSERT INTO public.collector_conformance_pass
                (measured_at, declaration_version, offering_history, offering_measured_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (singleton) DO UPDATE SET
                measured_at = EXCLUDED.measured_at, declaration_version = EXCLUDED.declaration_version,
                offering_history = EXCLUDED.offering_history, offering_measured_at = EXCLUDED.offering_measured_at
        """, (now, version, Jsonb(history), offering_at))
        LOGGER.info("Declaration conformance health: %s", health_state(cursor))


def health_state(cursor):
    cursor.execute("""
        SELECT count(*) FILTER (WHERE closed_at IS NULL AND classification <> 'widening'),
               count(*) FILTER (WHERE closed_at IS NULL AND issue_pending AND classification <> 'widening')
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
