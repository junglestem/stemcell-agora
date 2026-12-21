"""Smart Board assist (#294).

The asked board is built literally and stays a complete prefix. A prompt profile may only
append components after that lead. Adding nothing is the result when the addition would
pass the stack cap or is already in the ask. A Lang profile never reaches this module.
"""
from __future__ import annotations

import json

from ..components import descriptors, lang
from .query import Query

STACK_LIMIT = 6  # a Stack holds at most six components (the integration prompt's cap)


def _norm(source: str) -> str:
    text = (source or "").replace("\r\n", "\n").strip()
    return text + "\n" if text else ""


def _stack_names(program: lang.Program) -> list[str]:
    root = program.by_name().get("root")
    if root is None or not isinstance(root.expr, lang.Call) or root.expr.name != "Stack" or not root.expr.args:
        return []
    arr = root.expr.args[0]
    if not isinstance(arr, lang.Arr):
        return []
    return [item.name for item in arr.items if isinstance(item, lang.Ref)]


def _args(args) -> tuple | None:
    out = []
    for arg in args:
        if isinstance(arg, lang.Str):
            out.append(("s", arg.value))
        elif isinstance(arg, lang.Num):
            out.append(("n", arg.value))
        elif isinstance(arg, lang.Lit):
            out.append(("l", arg.value))
        elif isinstance(arg, lang.Ref):
            out.append(("r", arg.name))
        elif isinstance(arg, lang.Arr):
            nested = _args(arg.items)
            if nested is None:
                return None
            out.append(("a", nested))
        else:
            return None
    return tuple(out)


def _closed(expr) -> bool:
    """A statement that carries its own arguments, so it can be appended without its siblings."""
    if not isinstance(expr, lang.Call):
        return False
    for node in lang.walk(expr):
        if isinstance(node, lang.Ref):
            return False
    return _args(expr.args) is not None


def _row_scope(query: Query) -> tuple:
    conditions = tuple(sorted(json.dumps(condition, sort_keys=True) for condition in query.describe()["where"]))
    return query.integration, query.entity, conditions, query.order_by, query.limit


def _key(program: lang.Program, name: str, components: dict, queries: dict[str, Query]):
    statement = program.by_name().get(name)
    if statement is None or not _closed(statement.expr):
        return None
    call = statement.expr
    args = _args(call.args)
    props = components.get(call.name, {}).get("props", [])
    binding = next((i for i, prop in enumerate(props) if prop["type"] == "dataset_ref"), None)
    if binding is None or binding >= len(args):
        return call.name, args

    alias = call.args[binding]
    dataset = queries.get(alias.value) if isinstance(alias, lang.Str) else None
    scope = _row_scope(dataset) if dataset else args[binding]
    if call.name in {"PieChart", "BarChart"} and len(args) >= 4:
        # Grouping and measure define the view. Titles and pie/donut styling are presentation.
        category, aggregate = args[2:4]
        measure = args[4] if len(args) > 4 and aggregate != ("s", "count") else None
        return "grouped_chart", scope, category, aggregate, measure
    return call.name, scope, tuple(
        arg for i, arg in enumerate(args) if i != binding and (i >= len(props) or props[i]["name"] not in {"title", "label"})
    )


def bound_queries(source: str) -> set[str]:
    """The query IDs bound by the final Stack, including its controls."""
    components = {desc["name"]: desc for desc in descriptors.load()["components"]}
    return {
        arg.value
        for statement in lang.parse(source).statements
        for node in lang.walk(statement.expr)
        if isinstance(node, lang.Call)
        for prop, arg in zip(components.get(node.name, {}).get("props", []), node.args)
        if prop["type"] == "dataset_ref" and isinstance(arg, lang.Str)
    }


def _line(source: str, name: str) -> str | None:
    for raw in source.splitlines():
        stripped = raw.strip()
        head, sep, _tail = stripped.partition("=")
        if sep and head.strip() == name:
            return stripped
    return None


def _fresh(name: str, used: set[str]) -> str | None:
    candidate = name if name.replace("_", "").isalpha() else "added"
    while candidate in used:
        candidate += "_added"
        if len(candidate) > 48:
            return None
    return candidate


def merge_lang(asked: str, extra: str, queries: list[Query] | tuple[Query, ...] = ()) -> str:
    """Asked components, unchanged and first. Extra components append, or the ask is returned alone."""
    asked_text = _norm(asked)
    if not asked_text:
        return asked_text
    try:
        asked_program = lang.parse(asked_text)
        extra_program = lang.parse(_norm(extra))
    except lang.LangSyntaxError:
        return asked_text
    asked_names = _stack_names(asked_program)
    if not asked_names:
        return asked_text
    components = {desc["name"]: desc for desc in descriptors.load()["components"]}
    by_id = {query.id: query for query in queries}
    asked_keys = []
    for name in asked_names:
        key = _key(asked_program, name, components, by_id)
        if key is None:
            return asked_text
        asked_keys.append(key)
    added_names: list[str] = []
    added_lines: list[str] = []
    used = set(asked_names)
    seen = set(asked_keys)
    for name in _stack_names(extra_program):
        key = _key(extra_program, name, components, by_id)
        if key is None or key in seen:
            continue
        fresh = _fresh(name, used)
        line = _line(extra, name)
        if fresh is None or line is None:
            return asked_text
        if fresh != name:
            line = fresh + " =" + line.partition("=")[2]
        used.add(fresh)
        seen.add(key)
        added_names.append(fresh)
        added_lines.append(line)
    if not added_names:
        return asked_text
    if len(asked_names) + len(added_names) > STACK_LIMIT:
        return asked_text
    asked_lines = []
    for name in asked_names:
        line = _line(asked_text, name)
        if line is None:
            return asked_text
        asked_lines.append(line)
    root = "root = Stack([" + ", ".join([*asked_names, *added_names]) + "])"
    return "\n".join([root, *asked_lines, *added_lines]) + "\n"
