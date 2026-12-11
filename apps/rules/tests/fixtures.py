"""JDM documents for the rules tests. Built here as plain dicts and dumped, the way a definition arrives: as text."""
import json


def input_node(schema=None):
    schema = {"type": "object", "properties": {"ph": {"type": "number"}}, "required": ["ph"]} if schema is None else schema
    return {"id": "in", "type": "inputNode", "name": "Request", "position": {"x": 0, "y": 0}, "content": {"schema": json.dumps(schema)}}


def table_node(rules):
    return {
        "id": "t", "type": "decisionTableNode", "name": "pH", "position": {"x": 1, "y": 0},
        "content": {
            "hitPolicy": "first", "inputs": [{"id": "i1", "name": "ph", "field": "ph"}],
            "outputs": [{"id": "o1", "name": "outcome", "field": "outcome"}, {"id": "o2", "name": "reason", "field": "reason"}],
            "rules": [{"_id": rid, "i1": cond, "o1": f'"{outcome}"', "o2": f'"{reason}"'} for rid, cond, outcome, reason in rules],
        },
    }


OUT = {"id": "out", "type": "outputNode", "name": "Response", "position": {"x": 2, "y": 0}}
EDGES = [{"id": "e1", "sourceId": "in", "targetId": "t", "type": "edge"}, {"id": "e2", "sourceId": "t", "targetId": "out", "type": "edge"}]


def ph_decision(low=5, high=7, catch_all=False, schema=None) -> dict:
    """pass inside [low, high], hold within one unit outside. No catch-all by default: anything further out matches NOTHING, which is
    exactly the shape on which the engine fails open."""
    rules = [
        ("r-pass", f">= {low} and <= {high}", "pass", "in range"),
        ("r-low", f">= {low - 1} and < {low}", "hold", "low"),
        ("r-high", f"> {high} and <= {high + 1}", "hold", "high"),
    ]
    if catch_all:
        rules.append(("r-fail", "", "fail", "far out of range"))
    return {"contentType": "application/vnd.gorules.decision", "nodes": [input_node(schema), table_node(rules), OUT], "edges": EDGES}


def dumps(doc) -> str:
    return json.dumps(doc, indent=2)
