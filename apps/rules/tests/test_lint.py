"""JDM lint and the input-shape check: pure functions, no database."""
import copy
import json

from django.test import SimpleTestCase

from apps.rules import jdm, services

from .fixtures import dumps, input_node, ph_decision


class LintTests(SimpleTestCase):
    def problems(self, doc):
        return services.lint(doc if isinstance(doc, str) else dumps(doc))

    def test_a_decision_table_graph_is_clean(self):
        self.assertEqual(self.problems(ph_decision()), [])

    def test_function_nodes_are_refused(self):
        doc = ph_decision()
        doc["nodes"].append({"id": "js", "type": "functionNode", "name": "x", "position": {"x": 1, "y": 1}, "content": "export const handler = async (i) => { return i; }"})
        found = self.problems(doc)
        self.assertEqual(len(found), 1)
        self.assertIn("function nodes are refused", found[0])
        self.assertIn("'js'", found[0])

    def test_a_function_node_is_refused_wherever_it_hides(self):
        doc = ph_decision()
        doc["nodes"].append({"id": "orphan", "type": "functionNode", "content": "x"})  # not connected to anything
        self.assertTrue(any("function" in p for p in self.problems(doc)))

    def test_nested_and_custom_nodes_are_refused_and_unknown_types_are_not_allowed(self):
        doc = ph_decision()
        doc["nodes"] += [
            {"id": "n1", "type": "decisionNode", "content": {"key": "other.json"}},
            {"id": "n2", "type": "customNode", "content": {}},
            {"id": "n3", "type": "somethingNew"},
        ]
        found = " | ".join(self.problems(doc))
        self.assertIn("nested decision is not version-pinned", found)
        self.assertIn("custom nodes are refused", found)
        self.assertIn("'somethingNew' is not allowed", found)

    def test_shape_of_the_graph(self):
        base = ph_decision()
        cases = {
            "two input nodes": lambda d: d["nodes"].append({**input_node(), "id": "in2"}),
            "no output node": lambda d: d["nodes"].remove(d["nodes"][2]),
            "duplicate id": lambda d: d["nodes"].append({"id": "t", "type": "expressionNode", "content": {}}),
            "dangling edge": lambda d: d["edges"].append({"id": "e9", "sourceId": "t", "targetId": "ghost"}),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                doc = copy.deepcopy(base)
                mutate(doc)
                self.assertTrue(self.problems(doc), name)

    def test_not_json_and_not_an_object_and_duplicate_keys(self):
        self.assertIn("not valid JSON", self.problems("{nope")[0])
        self.assertIn("must be a JSON object", self.problems("[]")[0])
        self.assertIn("no nodes", self.problems("{}")[0])
        dup = dumps(ph_decision()).replace('"type": "inputNode"', '"type": "inputNode", "type": "outputNode"', 1)
        self.assertIn("duplicate object key", self.problems(dup)[0])

    def test_the_input_shape_must_be_declared_and_within_the_supported_subset(self):
        def with_node(node):
            doc = ph_decision()
            doc["nodes"][0] = node
            return self.problems(doc)

        none_declared = input_node()
        none_declared["content"] = {}
        self.assertIn("declare the input shape", with_node(none_declared)[0])
        self.assertTrue(with_node({**input_node(), "content": {"schema": "{bad"}}))
        self.assertTrue(with_node(input_node({"type": "array"})))
        self.assertTrue(with_node(input_node({"type": "object", "properties": {"a": {"type": "number", "pattern": "x"}}})))  # unsupported keyword
        self.assertTrue(with_node(input_node({"type": "object", "properties": {"a": {"type": "decimal"}}})))
        self.assertTrue(with_node(input_node({"type": "object", "properties": {"a": {}}})))  # a field with no type is not a shape


SCHEMA = {
    "type": "object",
    "properties": {
        "ph": {"type": "number", "minimum": 0, "maximum": 14},
        "lot": {"type": "string", "minLength": 1},
        "n": {"type": "integer"},
        "grade": {"type": "string", "enum": ["a", "b"]},
        "tags": {"type": "array", "items": {"type": "string"}},
        "meta": {"type": "object", "properties": {"site": {"type": "string"}}, "required": ["site"], "additionalProperties": False},
        "opt": {"type": ["number", "null"]},
    },
    "required": ["ph", "lot"],
}


class InputShapeTests(SimpleTestCase):
    def check(self, value):
        return jdm.validate_input(SCHEMA, value)

    def test_a_conforming_input_has_no_problems(self):
        self.assertEqual(self.check({"ph": 6.5, "lot": "L1", "n": 3, "grade": "a", "tags": ["x"], "meta": {"site": "N"}, "opt": None}), [])
        self.assertEqual(self.check({"ph": 6, "lot": "L1", "n": 3.0}), [])  # an integral float is an integer; an int is a number

    def test_what_the_engine_lets_through_is_refused_here(self):
        cases = {
            "missing required": {"lot": "L1"},
            "null where a number is declared": {"ph": None, "lot": "L1"},
            "string where a number is declared": {"ph": "6.5", "lot": "L1"},
            "bool is not a number": {"ph": True, "lot": "L1"},
            "bool is not an integer": {"ph": 6, "lot": "L1", "n": False},
            "out of declared range": {"ph": 99, "lot": "L1"},
            "below range": {"ph": -1, "lot": "L1"},
            "non-integer": {"ph": 6, "lot": "L1", "n": 1.5},
            "outside the enum": {"ph": 6, "lot": "L1", "grade": "z"},
            "empty string": {"ph": 6, "lot": ""},
            "wrong item type": {"ph": 6, "lot": "L1", "tags": ["x", 3]},
            "nested missing": {"ph": 6, "lot": "L1", "meta": {}},
            "nested extra field": {"ph": 6, "lot": "L1", "meta": {"site": "N", "x": 1}},
            "not an object": [],
            "infinity": {"ph": float("inf"), "lot": "L1"},
        }
        for name, value in cases.items():
            with self.subTest(name):
                self.assertTrue(self.check(value), name)

    def test_problems_name_the_field(self):
        self.assertEqual(self.check({"lot": "L1"}), ["input.ph: required and missing"])
        self.assertEqual(self.check({"ph": "x", "lot": "L1"}), ["input.ph: expected number, got str"])
        self.assertEqual(self.check({"ph": None, "lot": "L1"}), ["input.ph: expected number, got null"])

    def test_the_schema_in_a_linted_document_round_trips(self):
        doc = jdm.parse(dumps(ph_decision()))
        self.assertEqual(jdm.input_schema(doc)["required"], ["ph"])
