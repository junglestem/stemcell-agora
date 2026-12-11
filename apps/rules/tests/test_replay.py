"""Replay determinism (spec §8): a historical decision event's inputs re-evaluate to identical outputs against the pinned definition."""
import copy
import json

from apps.rules import loader, services

from .fixtures import ph_decision
from .test_evaluate import RulesCase

INPUTS = [{"ph": 6.1}, {"ph": 5}, {"ph": 7}, {"ph": 4.2}, {"ph": 7.9}, {"ph": 5.0000001}]


class ReplayTests(RulesCase):
    def record(self, version):
        """What a decision event stores: the evidence, through JSON (it lives in a database row)."""
        return [json.loads(json.dumps(services.evaluate("qc.ph", version, ctx, trace=bool(i % 2)).evidence())) for i, ctx in enumerate(INPUTS)]

    def test_recorded_inputs_reproduce_identical_outputs(self):
        v1 = self.publish(ph_decision(5, 7)).version
        events = self.record(v1)
        for event in events:
            replayed = services.replay(event)
            self.assertEqual(replayed.evidence()["output"], event["output"])
            self.assertEqual((replayed.outcome, replayed.content_hash, replayed.input), (event["outcome"], event["content_hash"], event["input"]))

    def test_replay_is_stable_across_a_cold_cache_and_a_repeat(self):
        v1 = self.publish().version
        events = self.record(v1)
        first = [services.replay(e).evidence() for e in events]
        loader.clear_cache()
        second = [services.replay(e).evidence() for e in events]
        self.assertEqual([e["output"] for e in first], [e["output"] for e in second])
        self.assertEqual([e["output"] for e in first], [e["output"] for e in events])

    def test_replay_runs_against_the_pinned_version_after_a_new_one_is_published(self):
        """The decision a batch was judged by is a lookup of its pinned version, never what is live today (spec §4)."""
        v1 = self.publish(ph_decision(5, 7)).version
        events = self.record(v1)
        v2 = self.publish(ph_decision(4, 8)).version  # supersedes v1; changes the answer for 4.2 and 7.9
        self.assertEqual(services.evaluate("qc.ph", v2, {"ph": 4.2}).outcome, "pass")
        loader.clear_cache()
        for event in events:
            self.assertEqual(event["version"], v1)
            self.assertEqual(services.replay(event).output, event["output"])

    def test_replay_notices_a_definition_that_is_not_the_one_used(self):
        v1 = self.publish().version
        event = self.record(v1)[0]
        tampered = copy.deepcopy(event)
        tampered["content_hash"] = "f" * 64
        with self.assertRaises(services.ReplayMismatch):
            services.replay(tampered)

    def test_replay_notices_an_output_that_does_not_reproduce(self):
        v1 = self.publish().version
        event = self.record(v1)[0]
        for field, value in (("output", {"outcome": "fail", "reason": "x"}), ("outcome", "fail")):
            tampered = copy.deepcopy(event)
            tampered[field] = value
            with self.subTest(field), self.assertRaises(services.ReplayMismatch):
                services.replay(tampered)

    def test_replay_of_a_different_engine_version_is_not_itself_a_mismatch(self):
        v1 = self.publish().version
        event = self.record(v1)[0]
        event["engine_version"] = "2.0.0"
        replayed = services.replay(event)
        self.assertEqual((replayed.engine_version, replayed.output), ("2.1.8", event["output"]))
