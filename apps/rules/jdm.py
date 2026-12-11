"""JDM lint and the input-shape check (spec §4). Pure functions over the document; no database, no engine.

**Lint.** A definition is data that the engine executes, so what a definition may contain is an allow-list, checked at import and
publish and again at load (a row written around the service is still refused before the engine sees it).

  * Node types allowed: input, output, decision table, expression and switch nodes. ZEN's expression language is sandboxed.
  * **Function nodes are refused.** A function node is arbitrary JavaScript carried as data.
  * Decision nodes (a graph calling another graph by key) are refused: the loader resolves `key@version` only, so a nested call would
    escape version pinning. Custom nodes are refused: no handler exists for them.
  * Exactly one input node, at least one output node, unique node ids, edges that join real nodes, no duplicate object keys.
  * The input node declares the shape of its input as a JSON Schema in its `schema` field (the GoRules convention), limited to the
    subset `validate_input` checks, so the shape that is declared is the shape that is enforced.

**Input shape.** The engine fails open on bad input: a missing field, a wrong type, a null or an out-of-range value returns an empty
result with no error (E0 finding 2). `validate_input` therefore runs BEFORE evaluation, against the schema the definition declares.
"""
import json
import math

NODE_TYPES = {"inputNode", "outputNode", "decisionTableNode", "expressionNode", "switchNode"}
REFUSED = {
    "functionNode": "function nodes are refused (arbitrary JavaScript as data)",
    "decisionNode": "decision nodes are refused (a nested decision is not version-pinned)",
    "customNode": "custom nodes are refused (no handler is registered for them)",
}

# The schema subset: per-keyword allowances, so that a schema using anything else is refused at lint rather than silently unenforced.
SCALAR_TYPES = {"string", "number", "integer", "boolean", "null"}
ALL_TYPES = SCALAR_TYPES | {"object", "array"}
SCHEMA_KEYWORDS = {"type", "properties", "required", "additionalProperties", "items", "enum", "minimum", "maximum", "minLength", "maxLength"}


class _DuplicateKey(ValueError):
    pass


def _no_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise _DuplicateKey(key)
        seen[key] = value
    return seen


def parse(jdm: str):
    """The JDM document, or raise ValueError with a plain reason."""
    try:
        doc = json.loads(jdm, object_pairs_hook=_no_duplicates)
    except _DuplicateKey as exc:
        raise ValueError(f"duplicate object key {exc.args[0]!r} (the document would mean different things to different readers)")
    except ValueError as exc:
        raise ValueError(f"not valid JSON: {exc}")
    if not isinstance(doc, dict):
        raise ValueError("the document must be a JSON object")
    return doc


def lint(jdm: str) -> list[str]:
    """Problems with a JDM document, as plain sentences. Empty means it may be stored, published and evaluated."""
    try:
        doc = parse(jdm)
    except ValueError as exc:
        return [str(exc)]
    problems: list[str] = []
    nodes, edges = doc.get("nodes"), doc.get("edges", [])
    if not isinstance(nodes, list) or not nodes:
        return ["the document has no nodes"]
    if not isinstance(edges, list):
        problems.append("edges must be a list")
        edges = []
    ids, inputs, outputs = set(), [], 0
    for index, node in enumerate(nodes):
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            problems.append(f"node {index} has no id")
            continue
        label = f"node {node['id']!r}"
        if node["id"] in ids:
            problems.append(f"{label}: the id is used twice")
        ids.add(node["id"])
        kind = node.get("type")
        if kind in REFUSED:
            problems.append(f"{label}: {REFUSED[kind]}")
        elif kind not in NODE_TYPES:
            problems.append(f"{label}: node type {kind!r} is not allowed")
        elif kind == "inputNode":
            inputs.append(node)
        elif kind == "outputNode":
            outputs += 1
    if len(inputs) != 1:
        problems.append(f"exactly one input node is required (found {len(inputs)})")
    else:
        problems += [f"input node: {p}" for p in _schema_problems_of(inputs[0])]
    if not outputs:
        problems.append("at least one output node is required")
    for edge in edges:
        if not isinstance(edge, dict) or edge.get("sourceId") not in ids or edge.get("targetId") not in ids:
            problems.append(f"edge {edge.get('id') if isinstance(edge, dict) else edge!r} does not join two nodes of this document")
    return problems


def input_schema(doc: dict) -> dict:
    """The declared input shape of a linted document."""
    (node,) = [n for n in doc["nodes"] if n.get("type") == "inputNode"]
    return json.loads(node["content"]["schema"])


def _schema_problems_of(node: dict) -> list[str]:
    content = node.get("content")
    raw = content.get("schema") if isinstance(content, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return ["declare the input shape: a JSON Schema in the node's `schema` field (the engine does not fail on bad input by itself)"]
    try:
        schema = json.loads(raw, object_pairs_hook=_no_duplicates)
    except ValueError as exc:
        return [f"the schema is not valid JSON: {exc}"]
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return ["the schema must describe an object (type \"object\")"]
    return _schema_problems(schema, "schema")


def _schema_problems(schema, path: str) -> list[str]:
    if not isinstance(schema, dict):
        return [f"{path}: must be an object"]
    problems = [f"{path}: keyword {k!r} is not supported" for k in sorted(set(schema) - SCHEMA_KEYWORDS)]
    types = schema.get("type")
    types = [types] if isinstance(types, str) else types
    if not isinstance(types, list) or not types or not all(t in ALL_TYPES for t in types):
        problems.append(f"{path}: `type` must be one of {sorted(ALL_TYPES)} (or a list of them)")
        types = []
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        problems.append(f"{path}: `properties` must be an object")
    else:
        for name, sub in properties.items():
            problems += _schema_problems(sub, f"{path}.{name}")
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        problems.append(f"{path}: `required` must be a list of field names")
    if "items" in schema:
        problems += _schema_problems(schema["items"], f"{path}[]")
    if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
        problems.append(f"{path}: `additionalProperties` must be true or false")
    if "enum" in schema and not isinstance(schema["enum"], list):
        problems.append(f"{path}: `enum` must be a list")
    for bound in ("minimum", "maximum", "minLength", "maxLength"):
        if bound in schema and (isinstance(schema[bound], bool) or not isinstance(schema[bound], (int, float))):
            problems.append(f"{path}: `{bound}` must be a number")
    return problems


def validate_input(schema: dict, value) -> list[str]:
    """Problems with `value` against a linted schema, as plain sentences. Empty means the input has the declared shape.

    Strict where the engine is loose: a boolean is never a number, an absent required field and a null are both failures, and
    `additionalProperties` defaults to allowed only because JSON Schema does (a decision that must refuse extra fields says so)."""
    return _check(schema, value, "input")


def _is_type(kind: str, value) -> bool:
    if kind == "null":
        return value is None
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return kind == "number" or (kind == "integer" and (isinstance(value, int) or value.is_integer()))


def _check(schema: dict, value, path: str) -> list[str]:
    types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    if not any(_is_type(t, value) for t in types):
        found = "null" if value is None else type(value).__name__
        return [f"{path}: expected {' or '.join(types)}, got {found}"]
    problems: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} is not one of {schema['enum']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"{path}: {value!r} is below the minimum {schema['minimum']!r}")
        if "maximum" in schema and value > schema["maximum"]:
            problems.append(f"{path}: {value!r} is above the maximum {schema['maximum']!r}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            problems.append(f"{path}: shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            problems.append(f"{path}: longer than {schema['maxLength']} characters")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                problems.append(f"{path}.{name}: required and missing")
        for name, item in value.items():
            if name in properties:
                problems += _check(properties[name], item, f"{path}.{name}")
            elif schema.get("additionalProperties", True) is False:
                problems.append(f"{path}.{name}: not a declared field")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            problems += _check(schema["items"], item, f"{path}[{index}]")
    return problems
