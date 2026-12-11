"""`evaluate`: the evidence shape, and fail closed on every way a decision could fail to be one."""
import copy
import json
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from apps.rules import loader, services
from apps.rules.models import DecisionDefinition
from config import testkit

from .fixtures import dumps, input_node, ph_decision


class RulesCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.publisher = testkit.user("pia@jstem.example")

    def setUp(self):
        loader.clear_cache()  # the cache is per process; rows made in a rolled-back test must not outlive it
        self.addCleanup(loader.clear_cache)

    def publish(self, doc=None, key="qc.ph"):
        row = services.import_definition(key, dumps(doc or ph_decision()))
        return services.publish(key, row.version, self.publisher)


class EvidenceTests(RulesCase):
    def test_a_decision_carries_the_spec_4_evidence(self):
        row = self.publish()
        decision = services.evaluate("qc.ph", row.version, {"ph": 6.1})
        self.assertEqual((decision.outcome, decision.output), ("pass", {"outcome": "pass", "reason": "in range"}))
        self.assertEqual(decision.evidence(), {
            "key": "qc.ph", "version": 1, "content_hash": row.content_hash, "engine_version": "2.1.8",
            "input": {"ph": 6.1}, "outcome": "pass", "output": {"outcome": "pass", "reason": "in range"}, "trace": None,
        })
        json.dumps(decision.evidence())  # a decision event stores it as JSON

    def test_a_hold(self):
        row = self.publish()
        self.assertEqual(services.evaluate("qc.ph", row.version, {"ph": 4.5}).outcome, "hold")
        self.assertEqual(services.evaluate("qc.ph", row.version, {"ph": 7.5}).output["reason"], "high")

    def test_the_engine_version_is_the_pinned_package(self):
        self.assertEqual(services.engine_version(), "2.1.8")

    def test_trace_is_off_by_default_and_rides_the_evidence_when_asked(self):
        row = self.publish()
        self.assertIsNone(services.evaluate("qc.ph", row.version, {"ph": 6}).evidence()["trace"])
        traced = services.evaluate("qc.ph", row.version, {"ph": 6}, trace=True)
        table = traced.evidence()["trace"]["t"]  # keyed by node id
        self.assertEqual(table["traceData"]["rule"]["_id"], "r-pass")  # which rule matched
        self.assertEqual((table["input"], table["output"]["outcome"]), ({"ph": 6}, "pass"))
        json.dumps(traced.evidence())

    def test_the_recorded_input_is_a_private_copy_of_exactly_what_was_evaluated(self):
        row = self.publish({**ph_decision(schema={"type": "object", "properties": {"ph": {"type": "number"}, "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["ph"]})})
        context = {"ph": 6, "tags": ["a"]}
        decision = services.evaluate("qc.ph", row.version, context)
        context["tags"].append("mutated-afterwards")
        context["ph"] = 99
        self.assertEqual(decision.input, {"ph": 6, "tags": ["a"]})

    def test_a_decision_is_frozen(self):
        row = self.publish()
        decision = services.evaluate("qc.ph", row.version, {"ph": 6})
        with self.assertRaises(Exception):
            decision.outcome = "fail"


class FailClosedTests(RulesCase):
    """The engine returns an empty result, with no error, for all of these (E0 finding 2). Here each one raises."""

    def setUp(self):
        super().setUp()
        self.version = self.publish().version

    def test_bad_input_raises_and_the_engine_is_never_asked(self):
        with mock.patch.object(loader, "engine", side_effect=AssertionError("the engine must not be called on invalid input")):
            for name, context in {
                "missing field": {}, "null": {"ph": None}, "wrong type": {"ph": "6.5"}, "bool": {"ph": True},
                "wrong name": {"pH": 6},
            }.items():
                with self.subTest(name), self.assertRaises(services.InvalidInput) as raised:
                    services.evaluate("qc.ph", self.version, context)
                self.assertTrue(raised.exception.problems)

    def test_the_engine_really_does_fail_open_without_our_check(self):
        """Why the check exists: given a definition that declares no schema, the engine returns `{}` for a missing field and does not
        raise. (A row like that cannot be stored through the service; it is written around it.)"""
        import zen

        doc = ph_decision()
        doc["nodes"][0]["content"] = {}
        engine = zen.ZenEngine({"loader": lambda ref: zen.ZenDecisionContent(dumps(doc))})
        self.assertEqual(engine.evaluate("x@1", {})["result"], {})
        self.assertEqual(engine.evaluate("x@1", {"ph": None})["result"], {})

    def test_input_that_is_not_plain_json_raises(self):
        for name, context in {"not an object": [("ph", 6)], "decimal": {"ph": Decimal("6.1")}, "nan": {"ph": float("nan")}, "set": {"ph": {1}}}.items():
            with self.subTest(name), self.assertRaises(services.InvalidInput):
                services.evaluate("qc.ph", self.version, context)

    def test_an_unmatched_decision_raises_and_never_defaults_to_pass(self):
        # pH 13 satisfies the declared shape and matches no rule: the engine returns {}.
        with self.assertRaises(services.NoMatch):
            services.evaluate("qc.ph", self.version, {"ph": 13})
        self.assertEqual(loader.engine().evaluate(f"qc.ph@{self.version}", {"ph": 13})["result"], {})  # the raw engine said nothing

    def test_a_catch_all_is_a_decision_not_a_failure(self):
        row = self.publish(ph_decision(catch_all=True))
        self.assertEqual(services.evaluate("qc.ph", row.version, {"ph": 13}).outcome, "fail")

    def test_a_result_without_an_outcome_raises(self):
        doc = ph_decision()
        for rule in doc["nodes"][1]["content"]["rules"]:
            rule["o1"] = ""  # the outcome column left empty: the table still matches and returns the other column
        row = self.publish(doc)
        with self.assertRaises(services.BadOutput):
            services.evaluate("qc.ph", row.version, {"ph": 6})

    def test_an_engine_fault_raises(self):
        doc = ph_decision()
        doc["nodes"][1] = {"id": "t", "type": "expressionNode", "name": "e", "content": {"expressions": [{"id": "x", "key": "outcome", "value": "ph +* 2 ("}]}}
        row = DecisionDefinition.objects.create(key="qc.broken", version=1, jdm=dumps(doc), content_hash=_hash(dumps(doc)), status="draft")
        with self.assertRaises(services.EvaluationFailed):
            services.evaluate("qc.broken", row.version, {"ph": 6}, allow_draft=True)

    def test_unknown_and_unpinned_references_raise(self):
        with self.assertRaises(services.DecisionNotFound):
            services.evaluate("qc.nope", 1, {"ph": 6})
        with self.assertRaises(services.DecisionNotFound):
            services.evaluate("qc.ph", 99, {"ph": 6})
        for ref in ("qc.ph", "qc.ph@", "@1", "qc.ph@0", "qc.ph@x"):
            with self.subTest(ref), self.assertRaises(services.DecisionNotFound):
                loader.callback(ref)

    def test_a_draft_is_not_evaluated_unless_the_caller_says_so(self):
        draft = services.import_definition("qc.ph", dumps(ph_decision(4, 8)))
        with self.assertRaises(services.DefinitionNotPublished):
            services.evaluate("qc.ph", draft.version, {"ph": 6})
        self.assertEqual(services.evaluate("qc.ph", draft.version, {"ph": 6}, allow_draft=True).outcome, "pass")

    def test_every_failure_is_a_rules_error(self):
        for exc in (services.InvalidInput, services.NoMatch, services.BadOutput, services.EvaluationFailed, services.DecisionNotFound,
                    services.DefinitionNotPublished, services.DefinitionInvalid, services.LintFailed, services.ReplayMismatch):
            self.assertTrue(issubclass(exc, services.RulesError), exc)


def _hash(text):
    return loader.sha256_hex(text)


class LintAtTheServiceTests(RulesCase):
    def test_import_refuses_a_function_node_and_stores_nothing(self):
        doc = ph_decision()
        doc["nodes"].append({"id": "js", "type": "functionNode", "content": "export const handler = async (i) => i"})
        with self.assertRaises(services.LintFailed) as raised:
            services.import_definition("qc.ph", dumps(doc))
        self.assertIn("function nodes are refused", raised.exception.problems[0])
        self.assertFalse(DecisionDefinition.objects.exists())

    def test_import_refuses_text_that_is_not_utf8(self):
        with self.assertRaises(services.LintFailed):
            services.import_definition("qc.ph", b"\xff\xfe{}")

    def test_import_accepts_bytes_and_keeps_them(self):
        text = dumps(ph_decision())
        row = services.import_definition("qc.ph", text.encode())
        self.assertEqual((row.jdm, row.content_hash), (text, _hash(text)))

    def test_a_function_node_written_around_the_service_is_still_never_run(self):
        """A script or a shell can write a row without the service's lint. The loader lints again, so the engine is never handed it."""
        doc = ph_decision()
        doc["nodes"].append({"id": "js", "type": "functionNode", "content": "export const handler = async (i) => ({ outcome: 'pass' })"})
        text = dumps(doc)
        DecisionDefinition.objects.create(
            key="qc.sneaky", version=1, jdm=text, content_hash=_hash(text), status="published", publisher=self.publisher, published_at="2026-12-10T00:00:00Z",
        )
        with mock.patch.object(loader, "engine", side_effect=AssertionError("the engine must not be reached")):
            with self.assertRaises(services.DefinitionInvalid):
                services.evaluate("qc.sneaky", 1, {"ph": 6})

    def test_publish_lints_again(self):
        doc = ph_decision()
        doc["nodes"].append({"id": "js", "type": "functionNode", "content": "x"})
        text = dumps(doc)
        row = DecisionDefinition.objects.create(key="qc.ph", version=1, jdm=text, content_hash=_hash(text))
        with self.assertRaises(services.LintFailed):
            services.publish("qc.ph", row.version, self.publisher)
        row.refresh_from_db()
        self.assertEqual(row.status, "draft")
