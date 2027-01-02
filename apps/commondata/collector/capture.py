"""Lossless change detection for observations with stable source identities."""
import hashlib
import json
from collections import defaultdict
from datetime import timezone
from itertools import groupby, islice

from psycopg.types.json import Jsonb


# Learn clock fields from consecutive exact observation-time transitions.
LEARNING_TRANSITIONS = 3
# Bound how many prior payloads are loaded at once.
COMPARE_SLICE = 64


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def payload_hash(payload, clock_fields=()):
    if clock_fields:
        payload = {key: value for key, value in payload.items() if key not in clock_fields}
    return hashlib.sha256(_json(payload).encode()).hexdigest()


def _clock(at):
    return at.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _at(payload, fields, observed):
    return {**payload, **dict.fromkeys(fields, _clock(observed))} if fields else payload


def matching_clock_fields(payload, learned, observed):
    if not isinstance(payload, dict) or not learned:
        return []
    stamp = _clock(observed)
    return [field for field in learned if payload.get(field) == stamp]


class Capture:
    def __init__(self, cursor, integration, now, *, complete, defer_write=False):
        self.cursor = cursor
        self.key = integration["key"]
        self.now = now
        self.snapshot = self._configuration(lock=not defer_write)
        evidence, node, domain, scope, settings = self.snapshot
        scope = json.loads(scope) if isinstance(scope, str) else scope
        settings = json.loads(settings) if isinstance(settings, str) else settings
        binding = payload_hash([node, domain, scope, settings])
        self.binding_matches = (
            str(integration["org_node_id"]), integration["rbac_domain"],
            integration.get("target_scope", {}), integration.get("settings", settings)
        ) == (node, domain, scope, settings)
        evidence = json.loads(evidence) if isinstance(evidence, str) else evidence
        self.complete = complete and self.binding_matches
        previous_binding = evidence.get("binding")
        self.binding_changed = previous_binding is not None and previous_binding != binding
        self.datasets = evidence.get("datasets", {}) if previous_binding == binding else {}
        self.binding = binding
        self.verified = set()
        self.dittos = 0

    def _configuration(self, *, lock=False):
        self.cursor.execute("""
            SELECT c.capture_evidence::text, i.org_node_id::text, i.rbac_domain, i.target_scope, i.settings
            FROM public.collector_capture_state c JOIN public.collector_integration i USING (integration_key)
            WHERE c.integration_key = %s
        """ + (" FOR NO KEY UPDATE OF c" if lock else ""), (self.key,))
        return self.cursor.fetchone()

    def configuration_changed(self):
        return self.snapshot != self._configuration()

    def prepare(self, observations, *, grouped=False, slice_size=None, retain_clock_fields=True):
        """Compare endpoint-ordered observations in slices, then learn once."""
        if not grouped:
            by_endpoint = defaultdict(list)
            for observation in observations:
                by_endpoint[observation[0]].append(observation)
            observations = (row for rows in by_endpoint.values() for row in rows)
        slice_size = COMPARE_SLICE if slice_size is None else slice_size
        candidates = defaultdict(set)
        invalidated = defaultdict(set)
        decisions = {}
        datasets = set()
        for endpoint, rows in groupby(observations, key=lambda row: row[0]):
            while segment := list(islice(rows, slice_size)):
                self._compare_slice(endpoint, segment, candidates, invalidated, decisions)
                if not retain_clock_fields:
                    for _, source, _, _, _ in segment:
                        key = endpoint, source
                        if key in decisions:
                            marker, digest, _ = decisions[key]
                            decisions[key] = marker, digest, None
                datasets.update(row[2] for row in segment)
        if self.complete:
            for dataset, fields in invalidated.items():
                state = self.datasets.setdefault(dataset, {})
                state["fields"] = sorted(set(state.get("fields", [])) - fields)
                candidates[dataset].difference_update(fields)
            self._learn(candidates, datasets)
        return decisions

    def _compare_slice(self, endpoint, segment, candidates, invalidated, decisions):
        sources = [row[1] for row in segment]
        prior = self._load_priors(endpoint, sources)
        try:
            for _endpoint, source, dataset, observed, payload in segment:
                previous = prior.get(source)
                if previous is None:
                    continue
                digest, seen, anchor, anchor_fields = previous
                if seen >= observed:
                    continue
                learned = self.datasets.get(dataset, {}).get("fields", [])
                clock_fields = matching_clock_fields(payload, learned, observed)
                digest_now = payload_hash(payload, clock_fields)
                # An anchor records the precise reconstruction rule used for its dittos.
                # Changing that rule requires a new full anchor.
                anchor_digest = digest if digest is not None else payload_hash(anchor, anchor_fields)
                projected_match = anchor_digest == (
                    digest_now if anchor_fields == clock_fields else payload_hash(payload, anchor_fields)
                )
                reconstructs = projected_match and _json(_at(anchor, anchor_fields, observed)) == _json(payload)
                exact_match = reconstructs and anchor_fields == clock_fields
                if projected_match and not reconstructs:
                    invalidated[dataset].update(anchor_fields)
                marker = ""
                if exact_match:
                    self.verified.add((endpoint, source))
                    if self.binding_matches and not self.binding_changed:
                        if digest is None:
                            # Rows written before cutover can lack a digest. Initialize
                            # the current pointer before the Ditto trigger advances it.
                            self.cursor.execute("""
                                UPDATE public.facts_record_current
                                SET payload_hash = %s, last_seen = %s
                                WHERE endpoint_id = %s AND source_record = %s
                            """, (anchor_digest, seen, endpoint, source))
                        marker = "ditto"
                decisions[endpoint, source] = (marker, digest_now, clock_fields)
                if (self.complete and isinstance(payload, dict) and isinstance(anchor, dict)
                        and payload.keys() == anchor.keys()):
                    baseline = _at(anchor, anchor_fields, seen)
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

    @property
    def can_retire(self):
        return self.complete and not self.binding_changed

    def retire(self, endpoint, present):
        self.cursor.execute("""
            INSERT INTO public.facts_fact (endpoint_id, source_record, observed_at, captured_at, state, marker)
            SELECT c.endpoint_id, c.source_record, %s, %s, 'settled', 'tombstone'
            FROM public.facts_record_current c
            JOIN public.facts_fact f ON f.id = c.fact_id
            WHERE c.endpoint_id = %s AND NOT (c.source_record = ANY(%s))
              AND COALESCE(c.last_seen, f.observed_at) < %s
            ON CONFLICT DO NOTHING
        """, (self.now, self.now, endpoint, sorted(present), self.now))

    def finish(self):
        if not self.binding_matches or (not self.complete and not self.dittos):
            return
        if self.complete:
            self.cursor.execute("""
                UPDATE public.collector_capture_state SET capture_evidence = %s WHERE integration_key = %s
            """, (Jsonb({"binding": self.binding, "datasets": self.datasets}), self.key))
        fields = sum(len(state.get("fields", [])) for state in self.datasets.values())
        self.cursor.execute("""
            INSERT INTO public.collector_capture_stat (integration_key, dittos, volatile_fields)
            VALUES (%s, %s, %s) ON CONFLICT (integration_key) DO UPDATE
            SET dittos = COALESCE(collector_capture_stat.dittos, 0) + EXCLUDED.dittos,
                volatile_fields = EXCLUDED.volatile_fields
        """, (self.key, self.dittos, fields))
