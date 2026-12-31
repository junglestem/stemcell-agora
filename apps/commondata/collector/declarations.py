"""Static declarations and findings shared by CI and collector housekeeping."""

from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path

from .catalog import datasets, payload_shapes, record_date_paths

FIELD_TYPES = frozenset({"null", "array", "object", "string", "number", "bool"})
INVENTORY_SHA256 = "635dc9bff9ae93882f3288842ddef6a1edad2fa2ac2612e03fb17412e41da955"


@dataclass(frozen=True)
class Field:
    path: str
    conditional: bool = False
    minimum_presence: float | None = None


def resolve(fields, path, *, wrapper_relative=False):
    if path in fields:
        return (path,)
    if wrapper_relative:
        return tuple(
            f"{wrapper}.{path}" for wrapper, (_, _, types) in fields.items()
            if "." not in wrapper and "object" in types.split(",")
            and f"{wrapper}.{path}" in fields
        )
    return ()


def declaration_metadata_errors(fields, declarations):
    for name, field in declarations.items():
        if field.conditional:
            if field.minimum_presence is None or not 0 < field.minimum_presence <= 1:
                yield f"{name}: conditional field needs a minimum presence in (0, 1]"
        elif field.minimum_presence is not None:
            yield f"{name}: strict field cannot state a conditional minimum"
        if not field.path or field.path not in fields:
            yield f"{name}: path {field.path!r} is absent from the declared shape"


def shape_errors(shapes):
    catalog = datasets()
    for integration, entries in shapes.items():
        for dataset, shape in entries.items():
            prefix = f"{integration}/{dataset}"
            if dataset not in catalog.get(integration, ()):
                yield f"{prefix}: shape has no catalog dataset"
                continue
            if not isinstance(shape, dict):
                yield f"{prefix}: shape must be an object"
                continue
            fields = shape.get("fields")
            sampled = shape.get("sampled")
            if (not isinstance(fields, dict) or type(sampled) is not int
                    or not 0 < sampled <= 200
                    or type(shape.get("currents")) is not int or shape["currents"] < sampled
                    or type(shape.get("cycles")) is not int or not 0 < shape["cycles"] <= shape["currents"]
                    or type(shape.get("paths_truncated")) is not bool
                    or any(not path or not isinstance(value, list) or len(value) != 3
                           or type(value[0]) is not int or type(value[1]) is not int
                           or not 0 <= value[1] <= value[0] <= sampled
                           or not isinstance(value[2], str) or not set(value[2].split(",")) <= FIELD_TYPES
                           for path, value in fields.items())):
                yield f"{prefix}: invalid staged field inventory"
                continue
            for path in record_date_paths(integration, dataset):
                if not resolve(fields, path, wrapper_relative=True):
                    yield f"{prefix}: date path {path!r} is absent from the declared shape"


def declaration_findings(integration, dataset, shape, projection):
    """Measure existing declarations against the inventory without changing them."""
    if shape is None:
        yield "incomplete-declaration", {
            "inventory_sha256": INVENTORY_SHA256, "declared_shape": False,
            "inventory_currents": 0,
        }
        return
    for name, field in projection.items():
        if not any(path in shape["fields"] for path in field):
            yield f"projection-path:{name}", {
                "paths": field, "inventory_sha256": INVENTORY_SHA256,
                "sampled": shape["sampled"], "currents": shape["currents"],
                "cycles": shape["cycles"], "present": 0,
                "paths_truncated": shape["paths_truncated"],
            }


@cache
def field_minimum():
    """Explicit expected-sparse projection fields, by integration/dataset/field."""
    return json.loads(Path(__file__).with_name("projection_expectations.json").read_text())


def projection_errors(shapes, projections, expectations):
    for integration, entries in expectations.items():
        for dataset, fields in entries.items():
            shape_fields = shapes.get(integration, {}).get(dataset, {}).get("fields", {})
            projection = projections.get((integration, dataset), {})
            for name, expectation in fields.items():
                prefix = f"{integration}/{dataset}/{name}"
                if not isinstance(expectation, dict) or set(expectation) != {"path", "minimum_presence"}:
                    yield f"{prefix}: invalid conditional field metadata"
                    continue
                path = expectation["path"]
                minimum = expectation["minimum_presence"]
                if not isinstance(path, str) or type(minimum) not in (int, float):
                    yield f"{prefix}: invalid conditional path or minimum"
                    continue
                if path not in projection.get(name, ()):
                    yield f"{prefix}: conditional path does not belong to this projection"
                for problem in declaration_metadata_errors(shape_fields, {name: Field(path, True, minimum)}):
                    yield f"{integration}/{dataset}: {problem}"
