"""Settle one spooled poll in the scheduler's existing transaction."""
import logging
from collections import Counter, defaultdict
from itertools import islice
from types import SimpleNamespace

from apps.commondata.collector import capture as comparison
from apps.commondata.collector.catalog import admission_refusal
from apps.commondata.collector.project import guard, guard_text
from apps.commondata.collector.stage import (
    _admits,
    _counts_as_staged,
    _endpoint,
    _finish_endpoints,
    _insert_fact,
    _retire_present,
    empty_dataset,
)
from apps.commondata.collector.window import cutoff


def _dataset(record):
    return empty_dataset(record.dataset) if record.empty else record.dataset


def _payload(integration, record, secrets):
    if record.state != "settled":
        return None
    payload = record.payload if record.payload is not None else {}
    if integration["key"] == "github" and isinstance(payload, dict) and record.scope:
        payload = {**payload, "_collector_account": record.scope.get("account")}
    return guard(payload, secrets)


def stage_spool(cursor, integration, spool, now, *, complete=True, complete_datasets=(),
                present_sources=None, prune_before=None, prune_datasets=(), gate_counts=None,
                empty_datasets=None, slice_size=None, deferred_capture=None):
    slice_size = comparison.COMPARE_SLICE if slice_size is None else slice_size
    if slice_size < 1:
        raise ValueError("Settlement slice size must be positive")
    secrets = integration.get("secrets") or []
    target_scope = integration.get("target_scope") or {}
    threshold = cutoff(now)
    prune_datasets = frozenset(str(dataset) for dataset in prune_datasets) if prune_before is not None else ()
    endpoints = {}
    touched = {}
    unique = Counter()
    eligible = defaultdict(dict)
    present = defaultdict(set)
    prune_present = defaultdict(set)
    unsafe = set()
    has_snapshot = False
    admitted_count = refused_dates = 0

    def date_refusal(record):
        if _counts_as_staged(record):
            return admission_refusal(integration["key"], record, threshold)
        return None

    for sequence, record in spool.records(cursor, slice_size):
        if record.empty:
            if empty_datasets is not None:
                empty_datasets.add(record.dataset)
        elif prune_before is not None and record.dataset in prune_datasets:
            prune_present[record.dataset].add(record.source_record)
        in_scope = _admits(integration, target_scope, record)
        countable = _counts_as_staged(record)
        counts = gate_counts.setdefault(record.dataset, Counter()) if gate_counts is not None and countable else None
        if counts is not None:
            counts["returned"] += 1
        if not in_scope:
            complete = False
            if counts is not None:
                counts["scope"] += 1
            continue
        if record.snapshot and record.state != "settled":
            complete = False
        reason = date_refusal(record)
        if reason is not None:
            refused_dates += 1
            if counts is not None:
                counts[reason] += 1
            continue
        dataset = _dataset(record)
        cached = endpoints.get(dataset)
        if cached is None or cached[1] != record.keep:
            cached = endpoints[dataset] = _endpoint(cursor, integration, record, dataset), record.keep
        endpoint = cached[0]
        touched[endpoint] = SimpleNamespace(keep=record.keep, prune_before=record.prune_before)
        source = guard_text(record.source_record, secrets) or "redacted"
        unique[endpoint, source] += 1
        present[endpoint].add(source)
        if not record.snapshot or source != record.source_record or unique[endpoint, source] > 1:
            unsafe.add(record.dataset)
        has_snapshot |= record.snapshot
        admitted_count += countable
        if (record.snapshot and countable and record.source_revision is None
                and record.observed_at is None and source == record.source_record):
            eligible[endpoint][source] = sequence

    if refused_dates:
        logging.getLogger("collector.retention").info(
            "Collector %s refused %d records at the record-date gate (cutoff %s)",
            integration["key"], refused_dates, threshold.isoformat(),
        )

    def observations():
        for endpoint, sources in eligible.items():
            sequences = iter(sorted(sequence for source, sequence in sources.items() if unique[endpoint, source] == 1))
            while batch := list(islice(sequences, slice_size)):
                for record in spool.selected_records(cursor, batch):
                    yield endpoint, record.source_record, record.dataset, now, _payload(integration, record, secrets)

    capture = None
    decisions = {}
    learned_fields = {}
    if has_snapshot or (complete and complete_datasets):
        capture = comparison.Capture(
            cursor, integration, now, complete=complete, defer_write=deferred_capture is not None,
        )
        # Learning replaces the lists in evidence. Keep the pre-learning lists
        # to reconstruct a full fact's clock-field selection during replay.
        learned_fields = {dataset: state.get("fields", []) for dataset, state in capture.datasets.items()}
        decisions = capture.prepare(
            observations(), grouped=True, slice_size=slice_size, retain_clock_fields=False,
        )

    staged = 0
    for _, record in spool.records(cursor, slice_size):
        if not _admits(integration, target_scope, record) or date_refusal(record) is not None:
            continue
        endpoint = endpoints[_dataset(record)][0]
        source = guard_text(record.source_record, secrets) or "redacted"
        payload = _payload(integration, record, secrets)
        key = endpoint, source
        marker, digest, fields = decisions.get(key, ("", None, []))
        if fields is None:
            fields = [] if marker else comparison.matching_clock_fields(
                payload, learned_fields.get(record.dataset), now,
            )
        if digest is None and source in eligible.get(endpoint, {}) and unique[key] == 1:
            digest = comparison.payload_hash(payload)
        changed = not capture or key not in capture.verified
        fact = _insert_fact(
            cursor, endpoint, record, record.observed_at or now, now, secrets, source, payload,
            marker, fields, changed,
        )
        if fact and _counts_as_staged(record):
            staged += 1
            if gate_counts is not None:
                gate_counts[record.dataset]["staged"] += 1
            if marker == "ditto":
                capture.dittos += 1
            elif digest is not None:
                cursor.execute("""
                    UPDATE public.facts_record_current SET payload_hash = %s
                    WHERE endpoint_id = %s AND source_record = %s AND fact_id = %s
                """, (digest, endpoint, source, fact))

    retired = 0
    if capture and capture.can_retire and complete_datasets:
        retired = _retire_present(cursor, integration, capture, complete_datasets, present_sources, present, unsafe)
    if capture:
        if deferred_capture is None:
            capture.finish()
        else:
            deferred_capture.append(capture)
    _finish_endpoints(cursor, integration, touched, prune_present, prune_datasets, prune_before)
    if complete and (staged or retired) and (not capture or capture.complete):
        integration["ditto_capture"] = bool(
            capture and admitted_count and capture.dittos == admitted_count and not retired
        )
    return staged
