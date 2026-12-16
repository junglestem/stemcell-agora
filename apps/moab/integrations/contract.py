"""Dataset shape contracts (#362, workstream 1): what an adapter's staged rows look like, declared once and held to what the staging code really writes.

The pattern is OpenDashboards' `SourceTool.output`: every data source declares an example of its own result so a dashboard can bind components to its fields, and the declaration is
checked against the real return shape. Here the CONTRACT of one staged dataset (an entity) is two things kept with its adapter:

  * the declared shape: the entity's fields and their types (`schema.Entity`, declared in the adapter's `integration.py`), and
  * a canonical sample: a few rows in exactly the shape the poller stages (`sample.py` beside it, passed as `Integration.sample`).

Three checks hold them together, none of which calls a model or the network:

  1. `sample_problems`: the sample conforms to the declared shape (CI, `apps.integrations.test_contract`, for every registered integration).
  2. `staged_problems`: what the adapter's staging code actually wrote (read back through its own `read`) conforms to the declared shape AND has the shape the sample shows
     (CI, one test per adapter beside the one that stages its fixtures).
  3. `bound_problems`: at render time, the rows a generated visual is about to be drawn from carry every field it binds, with values of the declared type. A mismatch is a broken
     visual, and it is never rendered (`generate` refuses plainly; it does not ask the model to retry, since nothing the model wrote is wrong).

A field the visual names that the contract does not declare is caught earlier still (`query.parse` and `registry.validate`, with the repair loop): the contract is what they check against."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Mapping

from ..scope import Scope

from .schema import Entity, Field

MAX_SAMPLE_ROWS = 3  # a canonical sample is an example of the shape, not a dataset
MAX_PROBLEMS = 12


class ShapeDrift(Exception):
    """The staged rows are not the shape the adapter declares: a visual drawn from them would be broken."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def kind_of(value) -> str:
    """The Python kind of one staged value, as a contract compares it: a sample and the staged rows must agree on it (a decimal staged as text stays text)."""
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "bool"
    return {int: "int", float: "float", str: "str"}.get(type(value), type(value).__name__)


def _number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return False
    try:
        return Decimal(str(value)).is_finite()
    except InvalidOperation:
        return False


def value_problem(spec: Field, value) -> str:
    """Why one staged value is not its declared type, or "" when it is (an empty value is always allowed: a field is empty when the source gave nothing)."""
    if value is None:
        return ""
    if spec.type == "string":
        ok = isinstance(value, str)
    elif spec.type == "integer":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif spec.type == "decimal":
        ok = _number(value)
    elif spec.type == "boolean":
        ok = isinstance(value, bool)
    elif spec.type == "date":
        try:
            ok = isinstance(value, str) and len(value) == 10 and date.fromisoformat(value) is not None
        except ValueError:
            ok = False
    else:  # enum
        ok = isinstance(value, str) and value in spec.values
    if ok:
        return ""
    return f"{spec.name}: {value!r} is not {'one of ' + str(list(spec.values)) if spec.type == 'enum' else ('an ' if spec.type[0] in 'aeiou' else 'a ') + spec.type}"


def row_problems(entity: Entity, rows, *, fields=None) -> list[str]:
    """What is wrong with these rows against the entity's declared shape, each problem once. With `fields` (the ones a visual binds), only those must be present and typed; with none
    (the CI check), the rows' keys must be EXACTLY the declared fields: a field cannot be declared that is not staged, nor staged without being declared."""
    problems: list[str] = []

    def note(text: str) -> None:
        if text not in problems:
            problems.append(text)

    declared = {f.name: f for f in entity.fields}
    for row in rows:
        if not isinstance(row, Mapping):
            note(f"{entity.name}: a row is not an object")
            continue
        if fields is None:
            for name in sorted(set(row) - set(declared)):
                note(f"{entity.name}.{name} is staged but not declared")
        for name in (declared if fields is None else fields):
            if name not in row:
                note(f"{entity.name}.{name} is declared but a staged row does not carry it")
            else:
                why = value_problem(declared[name], row[name])
                if why:
                    note(f"{entity.name}.{why}")
        if len(problems) >= MAX_PROBLEMS:
            break
    return problems[:MAX_PROBLEMS]


def bound_problems(entity: Entity, rows, fields) -> list[str]:
    """The render-time check: do the rows about to be drawn carry the fields a visual binds, as the contract declares them?"""
    return row_problems(entity, rows, fields=list(fields))


def _kinds(rows, name: str) -> set[str]:
    return {kind_of(row.get(name)) for row in rows} - {"none"}


def sample_problems(integration) -> list[str]:
    """Does the integration publish a canonical sample for every entity it declares, shaped like the declaration?"""
    problems: list[str] = []
    names = {e.name for e in integration.schema.entities}
    for extra in sorted(set(integration.sample) - names):
        problems.append(f"the sample names an entity the schema does not declare: {extra}")
    for entity in integration.schema.entities:
        rows = integration.sample.get(entity.name)
        if not rows:
            problems.append(f"{entity.name}: no canonical sample")
            continue
        if len(rows) > MAX_SAMPLE_ROWS:
            problems.append(f"{entity.name}: the sample holds {len(rows)} rows; it is an example of the shape, at most {MAX_SAMPLE_ROWS}")
        problems += row_problems(entity, rows)
        for f in entity.fields:
            if not _kinds(rows, f.name):
                problems.append(f"{entity.name}.{f.name}: the sample never shows a value for it")
    return problems


def staged_problems(integration, scope: Scope) -> list[str]:
    """Does what the adapter's staging code wrote (read back through its own `read`, so poll first) have the declared shape and the shape its sample shows? Every entity must have
    staged rows: an entity the poller writes nothing for is a contract nobody is keeping."""
    problems: list[str] = []
    for entity in integration.schema.entities:
        staged = integration.read(entity.name, scope).rows
        if not staged:
            problems.append(f"{entity.name}: nothing is staged for it")
            continue
        problems += row_problems(entity, staged)
        sample = integration.sample.get(entity.name) or []
        for f in entity.fields:
            seen, shown = _kinds(staged, f.name), _kinds(sample, f.name)
            if seen and shown and not shown <= seen:
                problems.append(f"{entity.name}.{f.name}: the sample shows {sorted(shown)} values and staging writes {sorted(seen)}")
    return problems
