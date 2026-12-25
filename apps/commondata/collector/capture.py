"""Lossless change detection for observations with stable source identities."""
import hashlib
import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from psycopg.types.json import Jsonb

from apps.logs import services as logs

LOGGER = logging.getLogger("collector")
WORKER = "promotion-worker"
BURN_IN = 4
LEARNING_TRANSITIONS = 3
SHADOW_CAPTURES = 12
SHADOW_TIME = timedelta(hours=1)
MASS_APPEND_MINIMUM = 10
# Prior payloads for one comparison query. A device row is tens of kilobytes, so
# the slice bounds that set; a high-churn endpoint takes several queries.
COMPARE_SLICE = 64


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def payload_hash(payload, clock_fields=()):
    if clock_fields:
        payload = {key: value for key, value in payload.items() if key not in clock_fields}
    return hashlib.sha256(_json(payload).encode()).hexdigest()


def _shape(value):
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return sorted({_json(_shape(item)) for item in value})
    return type(value).__name__


def _clock(at):
    return at.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _at(payload, fields, observed):
    return {**payload, **dict.fromkeys(fields, _clock(observed))} if fields else payload


def _record_log(cursor, key, node_id, kind, summary, detail, now, actor=None):
    cursor.execute("SELECT tenant_id FROM public.tenancy_orgnode WHERE id = %s", (node_id,))
    tenant_id = cursor.fetchone()[0]
    logs.record(
        SimpleNamespace(pk=tenant_id), kind, summary, subject=key,
        node=SimpleNamespace(pk=node_id, tenant_id=tenant_id), actor=actor,
        detail=detail, at=now, using=cursor.db.alias,
    )


def audit_mode(cursor, key, node_id, old, new, reason, now, *, actor=None):
    _record_log(
        cursor, key, node_id, logs.LogEntry.STATUS_CHANGE, f"Capture mode changed from {old} to {new}",
        {"action": logs.CAPTURE_MODE_ACTION, "from": old, "to": new, "reason": reason,
         "set_by": WORKER if actor is None else actor.email},
        now, actor,
    )


class Capture:
    def __init__(self, cursor, integration, now, *, complete):
        self.cursor = cursor
        self.integration = integration
        self.key = integration["key"]
        self.now = now
        cursor.execute("""
            SELECT capture_mode, capture_pinned, capture_set_at, capture_evidence,
                   org_node_id::text, rbac_domain, target_scope, settings
            FROM public.collector_integration WHERE integration_key = %s FOR NO KEY UPDATE
        """, (self.key,))
        self.mode, self.pinned, set_at, evidence, node, domain, scope, settings = cursor.fetchone()
        scope = json.loads(scope) if isinstance(scope, str) else scope
        settings = json.loads(settings) if isinstance(settings, str) else settings
        binding = payload_hash([node, domain, scope, settings])
        self.complete = complete and (
            str(integration["org_node_id"]), integration["rbac_domain"],
            integration.get("target_scope", {}), integration.get("settings", settings)
        ) == (node, domain, scope, settings)
        self.evidence = json.loads(evidence) if isinstance(evidence, str) else evidence
        # A manual change (including release to automatic) starts a fresh evaluation.
        self.provenance = set_at.isoformat() if set_at is not None else None
        previous_binding = self.evidence.get("binding")
        self.binding_changed = previous_binding is not None and previous_binding != binding
        if previous_binding != binding:
            self.evidence.pop("datasets", None)
            self.evidence.pop("shapes", None)
            self._reset_window()
        self.evidence["binding"] = binding
        if self.evidence.get("provenance") != self.provenance:
            self._reset_window()
        self.datasets = self.evidence.setdefault("datasets", {})
        self.shape_changed = self.anomaly = self.classification_changed = self.mass_append = False
        self.verified = set()
        self.matched = self.false = self.compared = self.dittos = self.full = 0
        self.eligible = 0

    def _reset_window(self):
        self.evidence.update(samples=0, since=self.now.isoformat(), matches=0, false=0)

    def prepare(self, observations):
        """Fold one endpoint at a time, then choose markers for the whole batch.

        A shape change still appends every dataset: nothing is marked until the
        last slice has been counted. Prior payloads are loaded per endpoint, in
        slices, and dropped before the next slice is loaded.
        """
        self.eligible = len(observations)
        if self.mode == "off":
            return {}

        grouped = defaultdict(list)
        for observation in observations:
            grouped[observation[0]].append(observation)
        shapes = defaultdict(set)
        candidates = defaultdict(set)
        invalidated = defaultdict(set)
        decisions = {}
        known_shapes = self.evidence.setdefault("shapes", {})
        for endpoint in list(grouped):
            rows = grouped.pop(endpoint)
            for start in range(0, len(rows), COMPARE_SLICE):
                self._compare_slice(
                    endpoint, rows[start:start + COMPARE_SLICE], shapes, candidates, invalidated, decisions,
                )
            del rows
        self.shape_changed = self.shape_changed or any(
            known_shapes.get(dataset) and not found.issubset(known_shapes[dataset])
            for dataset, found in shapes.items()
        )

        ready = self.evidence.get("samples", 0) >= BURN_IN
        if self.shape_changed:
            self.datasets.clear()
            known_shapes.clear()
            if self.complete:
                known_shapes.update({key: sorted(found) for key, found in shapes.items()})
            self.verified.clear()
            return {}
        if self.complete:
            for dataset, found in shapes.items():
                known_shapes.setdefault(dataset, sorted(found))
            for dataset, fields in invalidated.items():
                state = self.datasets.get(dataset, {})
                state["fields"] = sorted(set(state.get("fields", [])) - fields)
                candidates[dataset].difference_update(fields)
            self._learn(candidates, shapes)
        self.mass_append = self.complete and self.compared >= MASS_APPEND_MINIMUM and 5 * self.full >= 4 * self.compared
        self.anomaly = self.false > 0 or (self.mode == "on" and ready and self.mass_append)
        allow = (ready and self.complete and self.mode == "on"
                 and not (self.anomaly or self.classification_changed))
        return {
            key: ("ditto" if match and allow else "", digest, field)
            for key, (match, digest, field) in decisions.items()
        }

    def _compare_slice(self, endpoint, segment, shapes, candidates, invalidated, decisions):
        sources = []
        for _endpoint, source, dataset, _observed, payload in segment:
            sources.append(source)
            shapes[dataset].add(payload_hash(_shape(payload)))
        prior = self._load_priors(endpoint, sources)
        try:
            for _endpoint, source, dataset, observed, payload in segment:
                previous = prior.get(source)
                if previous is None:
                    continue
                digest, seen, anchor, anchor_fields = previous
                if seen >= observed:
                    continue
                if _shape(anchor) != _shape(payload):
                    self.shape_changed = True
                    continue
                baseline = _at(anchor, anchor_fields, seen)
                learned = self.datasets.get(dataset, {}).get("fields", [])
                clock_fields = [
                    field for field in learned if isinstance(payload, dict) and payload.get(field) == _clock(observed)
                ]
                digest_now = payload_hash(payload, clock_fields)
                # An anchor records the precise reconstruction rule used for its dittos.
                # Changing that rule requires a new full anchor.
                projected_match = digest == (
                    digest_now if anchor_fields == clock_fields else payload_hash(payload, anchor_fields)
                )
                reconstructs = projected_match and _json(_at(anchor, anchor_fields, observed)) == _json(payload)
                exact_match = reconstructs and anchor_fields == clock_fields
                if projected_match and not reconstructs:
                    self.false += 1
                    invalidated[dataset].update(set(anchor_fields) - set(clock_fields))
                self.compared += 1
                self.matched += int(exact_match)
                self.full += int(not exact_match)
                decisions[endpoint, source] = (exact_match, digest_now, clock_fields)
                if exact_match:
                    self.verified.add((endpoint, source))
                if self.complete and isinstance(payload, dict):
                    changed = [key for key in payload if _json(payload[key]) != _json(baseline[key])]
                    if len(changed) == 1:
                        name = changed[0]
                        if payload[name] == _clock(observed) and baseline[name] == _clock(seen):
                            candidates[dataset].add(name)
        finally:
            prior.clear()

    def _load_priors(self, endpoint, sources):
        self.cursor.execute("""
            SELECT c.source_record, c.payload_hash,
                   COALESCE(c.last_seen, f.observed_at), f.payload::text, f.clock_fields
            FROM public.facts_record_current c
            JOIN public.facts_fact f ON f.id = c.fact_id
            WHERE c.endpoint_id = %s AND c.source_record = ANY(%s)
        """, (endpoint, sorted(sources)))
        return {
            source: (digest, seen, json.loads(payload), fields)
            for source, digest, seen, payload, fields in self.cursor.fetchall()
        }

    def _learn(self, candidates, datasets):
        for dataset in datasets:
            state = self.datasets.setdefault(dataset, {})
            learned = set(state.get("fields", []))
            previous = state.get("candidates", {})
            counts = {name: previous.get(name, 0) + 1 for name in candidates[dataset] - learned}
            new_fields = {name for name, count in counts.items() if count >= LEARNING_TRANSITIONS}
            state["fields"] = sorted(learned | new_fields)
            state["candidates"] = {name: count for name, count in counts.items() if name not in new_fields}
            if new_fields:
                self.classification_changed = True
                self._reset_window()

    @property
    def can_retire(self):
        # Absence is independent of payload dedup. Shadow and on both retire records a
        # complete capture did not return. Off keeps the pre-engine pointer behavior.
        return (self.complete and self.mode in ("shadow", "on") and self.evidence.get("samples", 0) >= BURN_IN
                and not (self.binding_changed or self.shape_changed or self.anomaly))

    def retire(self, endpoint, present):
        self.cursor.execute("""
            INSERT INTO public.facts_fact (endpoint_id, source_record, observed_at, state, marker)
            SELECT c.endpoint_id, c.source_record, %s, 'settled', 'tombstone'
            FROM public.facts_record_current c
            JOIN public.facts_fact f ON f.id = c.fact_id
            WHERE c.endpoint_id = %s AND NOT (c.source_record = ANY(%s))
              AND COALESCE(c.last_seen, f.observed_at) < %s
            ON CONFLICT DO NOTHING
        """, (self.now, endpoint, sorted(present), self.now))

    def finish(self):
        if not self.eligible and not self.shape_changed:
            return
        before, after, reason = self.mode, self.mode, ""
        if self.shape_changed or self.anomaly:
            self._reset_window()
            if self.mode == "on":
                after = "shadow"
                reason = ("Record shape changed." if self.shape_changed else
                          "Projected match failed verification." if self.false else "Mass append detected.")
        elif self.complete and self.mode == "off":
            after, reason = "shadow", "Started shadow capture for stable source records."
            self._reset_window()
        elif self.complete and self.compared and not self.classification_changed:
            self.evidence["samples"] = self.evidence.get("samples", 0) + 1
            self.evidence.setdefault("since", self.now.isoformat())
            self.evidence["matches"] = self.evidence.get("matches", 0) + self.matched
            self.evidence["false"] = self.evidence.get("false", 0) + self.false

        samples = self.evidence.get("samples", 0)
        since = datetime.fromisoformat(self.evidence.get("since", self.now.isoformat()))
        window_false = self.evidence.get("false", 0) + (self.false if self.shape_changed or self.anomaly else 0)
        criteria = {
            "minimum_captures": samples >= SHADOW_CAPTURES,
            "minimum_time": self.now - since >= SHADOW_TIME,
            # Live dittos wait until shadow has checked at least one would-be ditto
            # against the full row it still stored.
            "verified_dittos": self.evidence.get("matches", 0) > 0,
            "zero_false_dittos": window_false == 0,
            "stable_classification_and_shape": not self.classification_changed and not self.shape_changed,
        }
        if before == "shadow" and self.complete and all(criteria.values()):
            after, reason = "on", "Shadow sample passed verification and stability thresholds."
        if self.pinned:
            after = before
        evaluation = {
            "mode": before, "pinned": self.pinned, "complete": self.complete, "samples": samples,
            "window_start": since.isoformat(), "compared": self.compared, "verified_dittos": self.matched,
            "false_dittos": self.false, "full": self.full, "shape_changed": self.shape_changed,
            "classification_changed": self.classification_changed, "mass_append": self.mass_append,
            "window_verified_dittos": self.evidence.get("matches", 0),
            "window_false_dittos": window_false, "criteria": criteria,
        }
        signature = [bool(ok) for ok in criteria.values()]
        # One application-log line when the verdict changes, not one per shadow poll.
        if (signature != self.evidence.get("criteria_met") or after != before or self.anomaly
                or self.shape_changed or self.classification_changed):
            self.evidence["criteria_met"] = signature
            LOGGER.info("Capture evaluation integration=%s %s", self.key, evaluation)
            outcomes = ", ".join(f"{name.replace('_', ' ')} {'met' if ok else 'pending'}"
                                 for name, ok in criteria.items())
            _record_log(
                self.cursor, self.key, self.integration["org_node_id"], logs.LogEntry.SYSTEM,
                f"Capture evaluation ({before}, {samples} captures, {self.matched} verified, "
                f"{self.false} false): {outcomes}.",
                evaluation, self.now,
            )

        if before != after:
            self.cursor.execute("""
                UPDATE public.collector_integration SET capture_mode = %s, capture_set_by = %s,
                    capture_set_kind = 'worker', capture_set_at = %s, capture_reason = %s
                WHERE integration_key = %s
            """, (after, WORKER, self.now, reason, self.key))
            audit_mode(self.cursor, self.key, self.integration["org_node_id"], before, after, reason, self.now)
            self.provenance = self.now.astimezone(timezone.utc).isoformat()
        self.evidence["provenance"] = self.provenance
        self.evidence["shadow_dittos"] = self.evidence.get("shadow_dittos", 0) + (
            self.matched if before == "shadow" and self.complete and not self.shape_changed else 0
        )
        self.evidence["stored_dittos"] = self.evidence.get("stored_dittos", 0) + self.dittos
        self.cursor.execute("""
            UPDATE public.collector_integration SET capture_evidence = %s WHERE integration_key = %s
        """, (Jsonb(self.evidence), self.key))
        active = after != "off"
        dittos = self.evidence["shadow_dittos" if after == "shadow" else "stored_dittos"]
        fields = sum(len(state.get("fields", [])) for state in self.datasets.values())
        self.cursor.execute("""
            INSERT INTO public.collector_capture_stat (integration_key, dedup_active, dittos, volatile_fields)
            VALUES (%s, %s, %s, %s) ON CONFLICT (integration_key) DO UPDATE
            SET dedup_active = EXCLUDED.dedup_active, dittos = EXCLUDED.dittos,
                volatile_fields = EXCLUDED.volatile_fields
        """, (self.key, active, dittos if active else None, fields if active else None))
