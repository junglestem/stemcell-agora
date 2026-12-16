"""registry seam: the composer's vocabulary (versioned descriptors) and the Lang gate."""
from __future__ import annotations

from . import composition, controls, descriptors, lang, layout
from .graduate import graduate
from .validate import MAX_LOGS, MAX_SERIES, Validation, catalog_for, manifest_for, validate

__all__ = ["composition", "controls", "layout", "MAX_LOGS", "MAX_SERIES", "Validation", "catalog_for", "manifest_for", "validate", "parse", "unparse", "without", "strip_calls", "walk", "Call", "Str", "version", "shape_of", "component_names", "LangSyntaxError", "apply_controls", "Applied", "graduate"]

LangSyntaxError = lang.LangSyntaxError
apply_controls = controls.apply  # the parameters a viewer chose on a view's controls, applied to the saved view's Lang (#238)
Applied = controls.Applied
parse = lang.parse
unparse = lang.unparse
without = lang.without
strip_calls = lang.strip_calls
walk = lang.walk
Call = lang.Call
Str = lang.Str


def shape_of(source: str) -> str:
    """How an answer is shaped: a `board` (the root is a Dashboard, #362) or a `stack` (the established shape: a column of components, also what a refusal is)."""
    try:
        root = lang.parse(source or "").by_name().get("root")
    except lang.LangSyntaxError:
        return "stack"
    return "board" if root is not None and isinstance(root.expr, lang.Call) and root.expr.name == "Dashboard" else "stack"


def version() -> int:
    return descriptors.load()["version"]


def component_names(scope=None) -> list[str]:
    return [c["name"] for c in manifest_for(scope)["components"]]
