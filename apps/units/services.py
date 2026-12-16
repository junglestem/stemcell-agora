"""Units' seam: units, containers and quantity patterns (issue #52). Contract and read path for consumers: docs/units.md.

Three kinds of caller, three kinds of function:

  * writes take an `actor` and authorize through the grant machinery: `units.manage` at the tenant's corporate node, which only the
    tenant owner's role carries (authoring is jungleSTEM-side; a tenant administrator is read-only). Each write locks the tenant row,
    changes the rows and leaves one audit entry, all in one transaction;
  * actor reads (`overview`, `can_view`) need `units.view` at the corporate node: the tenant owner and the tenant administrators;
  * reference reads (`reference_snapshot`, `resolve_pattern`) take no actor. They are the machine and in-process path: the sync endpoint
    (apps.oidc) authenticates the consumer before it calls them, and Agora's own modules call them directly. They only read.

The pattern rule: for (context, unit, container) the container's own pattern for that context wins; else the unit's pattern for that
context; else the unit's `default` pattern (which always exists: a unit is created with it and it cannot be deleted). Nothing falls back
to a built-in pattern.
"""
import hashlib
import json
import tomllib
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connections, transaction
from django.utils import timezone

from apps.access import services as access
from apps.tenancy import services as tenancy

from .models import CODE_VALIDATOR, INT_DIGITS_MAX, SCALE_MAX, Container, Pattern, Unit

VIEW, MANAGE = "units.view", "units.manage"
DEFAULT_CONTEXT = Pattern.DEFAULT_CONTEXT
# The context whose pattern a container's default amount must satisfy (Canopy's ruling, committee #22: the amount a container fills with).
CONTAINER_DEFAULT_CONTEXT = "fill"
STARTER_PATH = Path(__file__).with_name("starter.toml")
SNAPSHOT_VERSION = 1

Tenant = tenancy.Tenant  # type name only


class UnitsError(ValueError):
    """Invalid units data. `errors` maps a field name (or "__all__") to a message shown beside the field."""

    def __init__(self, errors: dict):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


class UnknownUnit(LookupError):
    """No unit has this code."""


class UnknownContainer(LookupError):
    """No container has this code."""


class PatternNotConfigured(LookupError):
    """No pattern resolves for the context and unit: a configuration defect, not bad input."""


# --- validation -----------------------------------------------------------------------------------------------------------
def _code(value, field, limit) -> str:
    value = (value or "").strip() if isinstance(value, str) or value is None else str(value).strip()
    if not value or len(value) > limit:
        raise UnitsError({field: f"Required, at most {limit} characters."})
    try:
        CODE_VALIDATOR(value)
    except ValidationError:
        raise UnitsError({field: "Use lowercase letters, digits and underscores, starting with a letter."}) from None
    return value


def _text(value, field, limit) -> str:
    value = (value or "").strip() if isinstance(value, str) or value is None else str(value).strip()
    if not value:
        raise UnitsError({field: "Required."})
    if len(value) > limit:
        raise UnitsError({field: f"At most {limit} characters."})
    return value


def _decimal(value, field, *, required=True) -> Decimal | None:
    """Exact decimals only: text, int or Decimal. A float is refused (it is already rounded), as are NaN and infinities."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise UnitsError({field: "Required."})
        return None
    if isinstance(value, bool) or isinstance(value, float):
        raise UnitsError({field: "Enter a plain number."})
    try:
        number = Decimal(value.strip() if isinstance(value, str) else value)
    except (InvalidOperation, ValueError, TypeError):
        raise UnitsError({field: "Enter a plain number."}) from None
    if not number.is_finite():
        raise UnitsError({field: "Enter a plain number."})
    return number


def _places(number: Decimal) -> int:
    """Decimal places the value needs, counted exactly from its digits (never rounded to the arithmetic context: `normalize` and `quantize`
    round or raise past 28 digits, so a huge or very long entry would be misjudged or crash)."""
    _sign, digits, exponent = number.as_tuple()
    if exponent >= 0 or not any(digits):
        return 0
    trailing = 0
    for digit in reversed(digits):
        if digit != 0 or trailing == -exponent:
            break
        trailing += 1
    return -exponent - trailing


def _int(value, field, low, high) -> int:
    try:
        if isinstance(value, bool) or isinstance(value, float):
            raise ValueError
        number = int(str(value).strip())
    except (ValueError, TypeError):
        raise UnitsError({field: "Enter a whole number."}) from None
    if not low <= number <= high:
        raise UnitsError({field: f"Between {low} and {high}."})
    return number


def _pattern_facts(fields: dict) -> dict:
    """Validate and normalize a pattern's structured fields."""
    errors, out = {}, {}
    for name, check in (
        ("int_digits", lambda v: _int(v, "int_digits", 1, INT_DIGITS_MAX)),
        ("scale", lambda v: _int(v, "scale", 0, SCALE_MAX)),
        ("step", lambda v: _decimal(v, "step")),
        ("min_value", lambda v: _decimal(v, "min_value")),
        ("max_value", lambda v: _decimal(v, "max_value", required=False)),
    ):
        try:
            out[name] = check(fields.get(name))
        except UnitsError as exc:
            errors.update(exc.errors)
    out["grouping"] = bool(fields.get("grouping", False))
    if errors:
        raise UnitsError(errors)
    shape = Pattern(int_digits=out["int_digits"], scale=out["scale"])
    if out["step"] <= 0:
        errors["step"] = "The step must be above zero."
    elif out["step"] > shape.natural_max:
        errors["step"] = "The step does not fit the pattern's width and decimal places."
    if out["min_value"] < 0:
        errors["min_value"] = "The minimum cannot be negative."
    if out["min_value"] > shape.natural_max:
        errors["min_value"] = "The minimum does not fit the pattern's width."
    if out["max_value"] is not None:
        if out["max_value"] > shape.natural_max:
            errors["max_value"] = "The maximum does not fit the pattern's width and decimal places."
        elif out["max_value"] < out["min_value"]:
            errors["max_value"] = "The maximum cannot be below the minimum."
    for name in ("step", "min_value", "max_value"):
        value = out[name]
        if name not in errors and value is not None and _places(value) > out["scale"]:
            errors[name] = f"Use at most {out['scale']} decimal place(s), the pattern's scale."
    if errors:
        raise UnitsError(errors)
    return out


def _nonconformity(amount: Decimal, pattern: Pattern) -> str:
    """Why `amount` does not fit `pattern` ('' when it does): width, decimal places, minimum and maximum. Never rounded."""
    if _places(amount) > pattern.scale:
        return f"more than {pattern.scale} decimal place(s)"
    if amount >= Decimal(10) ** pattern.int_digits:
        return f"more than {pattern.int_digits} integer digit(s)"
    if amount < pattern.min_value:
        return f"below the minimum {pattern.min_value.normalize():f}"
    if pattern.max_value is not None and amount > pattern.max_value:
        return f"above the maximum {pattern.max_value.normalize():f}"
    return ""


# --- resolution (no actor) ------------------------------------------------------------------------------------------------
def _unit(tenant: Tenant, code) -> Unit:
    unit = Unit.objects.filter(tenant=tenant, code=code).first()
    if unit is None:
        raise UnknownUnit(f"Unknown unit {code!r}.")
    return unit


def _container(tenant: Tenant, code) -> Container:
    box = Container.objects.select_related("unit").filter(tenant=tenant, code=code).first()
    if box is None:
        raise UnknownContainer(f"Unknown container {code!r}.")
    return box


def _resolve(unit: Unit, context: str, container: Container | None, *, exclude=None) -> Pattern:
    rows = Pattern.objects.filter(unit=unit, context__in={context, DEFAULT_CONTEXT})
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    by_key = {(p.context, p.container_id): p for p in rows}
    candidates = [(context, container.pk)] if container is not None else []
    candidates += [(context, None), (DEFAULT_CONTEXT, None)]
    for key in candidates:
        if key in by_key:
            return by_key[key]
    raise PatternNotConfigured(f"No pattern for context {context!r} on unit {unit.code!r}.")


def resolve_pattern(tenant: Tenant, context: str, unit: str, container: str | None = None) -> Pattern:
    """The pattern for (context, unit[, container]): the container's own for that context, else the unit's for that context, else the
    unit's default. Unknown unit or container raise the Unknown* errors; a container measured in another unit is a UnitsError."""
    unit_row = _unit(tenant, unit)
    box = _container(tenant, container) if container is not None else None
    if box is not None and box.unit_id != unit_row.pk:
        raise UnitsError({"container": "The container is measured in a different unit."})
    return _resolve(unit_row, context, box)


def _default_problems(unit: Unit) -> list[str]:
    """Container defaults of this unit that no longer fit the pattern they resolve to (the fill context). Archived containers count."""
    problems = []
    for box in Container.objects.filter(unit=unit):
        pattern = _resolve(unit, CONTAINER_DEFAULT_CONTEXT, box)
        why = _nonconformity(box.default_amount, pattern)
        if why:
            problems.append(f"{box.code} ({box.default_amount.normalize():f}) is {why}")
    return problems


def _guard_defaults(unit: Unit) -> None:
    problems = _default_problems(unit)
    if problems:
        raise UnitsError({"__all__": "This would leave container defaults that do not fit their pattern: " + "; ".join(problems) + "."})


def _pattern_row(p: Pattern, unit_code: str, container_code: str | None) -> dict:
    plain = lambda d: format(d.normalize(), "f")  # noqa: E731  (a plain string, never exponent notation)
    return {
        "context": p.context, "unit": unit_code, "container": container_code, "int_digits": p.int_digits, "scale": p.scale,
        "step": plain(p.step), "min_value": plain(p.min_value), "max_value": plain(p.max_value) if p.max_value is not None else None,
        "grouping": p.grouping,
    }


@contextmanager
def _one_snapshot():
    """Every query inside sees the database as of one instant. PostgreSQL's default (READ COMMITTED) takes a fresh snapshot per statement,
    so rows committed between two statements would show up in the second and not the first. Opened outermost, this transaction is
    REPEATABLE READ and read only; opened inside a caller's transaction, that transaction's own isolation governs (it cannot be changed
    after its first query)."""
    nested = connections[settings.AGORA_DB_ALIAS].in_atomic_block
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        if not nested:
            with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield


def _units_of(tenant: Tenant) -> list:
    return list(Unit.objects.filter(tenant=tenant).order_by("code"))


def _containers_of(tenant: Tenant) -> list:
    return list(Container.objects.filter(tenant=tenant).order_by("code"))


def _patterns_of(tenant: Tenant) -> list:
    return list(Pattern.objects.filter(unit__tenant=tenant))


def reference_snapshot(tenant: Tenant) -> dict:
    """The tenant's units, containers and patterns, whole and in a stable order: the document consumers read (docs/units.md). Inactive
    units and containers are included with `active: false`, because they still resolve for records that carry them. The `etag` is a hash
    of the content, so it changes exactly when the data does. The three sets are read from one database snapshot, so the document is
    internally consistent however writes interleave: every pattern's unit and container is in it."""
    with _one_snapshot():
        units, boxes, rows = _units_of(tenant), _containers_of(tenant), _patterns_of(tenant)
    codes = {u.pk: u.code for u in units}
    box_codes = {b.pk: b.code for b in boxes}
    patterns = [_pattern_row(p, codes[p.unit_id], box_codes.get(p.container_id)) for p in rows]
    patterns.sort(key=lambda r: (r["unit"], r["context"], r["container"] or ""))
    body = {
        "version": SNAPSHOT_VERSION,
        "units": [{"code": u.code, "name": u.name, "name_plural": u.name_plural, "symbol": u.symbol, "active": u.active} for u in units],
        "containers": [
            {"code": b.code, "name": b.name, "unit": codes[b.unit_id], "default_amount": format(b.default_amount.normalize(), "f"), "active": b.active}
            for b in boxes
        ],
        "patterns": patterns,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {**body, "etag": digest}


# --- actor reads ----------------------------------------------------------------------------------------------------------
def can_view(actor, tenant: Tenant) -> bool:
    return access.authority(actor).has_permission(tenancy.root_of(tenant), VIEW)


def can_manage(actor, tenant: Tenant) -> bool:
    return access.authority(actor).has_permission(tenancy.root_of(tenant), MANAGE)


def overview(actor, tenant: Tenant) -> dict:
    """What the Units page shows: units with their containers and patterns. Raises PolicyDenied without units.view."""
    access.require_permission(actor, VIEW, tenancy.root_of(tenant))
    units = list(Unit.objects.filter(tenant=tenant).order_by("code"))
    containers = list(Container.objects.filter(tenant=tenant).select_related("unit").order_by("code"))
    patterns = list(Pattern.objects.filter(unit__tenant=tenant).select_related("unit", "container"))
    patterns.sort(key=lambda p: (p.unit.code, p.context, p.container.code if p.container_id else ""))
    return {"units": units, "containers": containers, "patterns": patterns}


def get_unit(actor, tenant: Tenant, code) -> Unit | None:
    if not can_view(actor, tenant):
        return None
    return Unit.objects.filter(tenant=tenant, code=code).first()


def get_container(actor, tenant: Tenant, code) -> Container | None:
    if not can_view(actor, tenant):
        return None
    return Container.objects.select_related("unit").filter(tenant=tenant, code=code).first()


# --- writes ---------------------------------------------------------------------------------------------------------------
def _begin(actor, tenant: Tenant) -> tuple[Tenant, object]:
    """Authorize and serialize a write: units.manage at the corporate node, then the tenant row locked so two edits cannot interleave."""
    root = tenancy.root_of(tenant)
    access.require_permission(actor, MANAGE, root)
    tenant = tenancy.lock_tenant(tenant.pk)
    if not tenant.is_active:
        raise UnitsError({"__all__": "The tenant is retired."})
    return tenant, root


def _unit_snapshot(u: Unit) -> dict:
    return {"code": u.code, "name": u.name, "name_plural": u.name_plural, "symbol": u.symbol, "active": u.active}


def _container_snapshot(b: Container, unit_code: str) -> dict:
    return {"code": b.code, "name": b.name, "unit": unit_code, "default_amount": format(b.default_amount.normalize(), "f"), "active": b.active}


def _create_pattern(unit: Unit, container: Container | None, context: str, facts: dict) -> Pattern:
    return Pattern.objects.create(unit=unit, container=container, context=context, **facts)


def _create_unit_rows(tenant: Tenant, code, name, name_plural, symbol, pattern_fields: dict) -> Unit:
    code = _code(code, "code", 16)
    errors = {}
    texts = {}
    for field, limit, value in (("name", 64, name), ("name_plural", 64, name_plural), ("symbol", 16, symbol)):
        try:
            texts[field] = _text(value, field, limit)
        except UnitsError as exc:
            errors.update(exc.errors)
    try:
        facts = _pattern_facts(pattern_fields)
    except UnitsError as exc:
        errors.update(exc.errors)
    if Unit.objects.filter(tenant=tenant, code=code).exists():
        errors["code"] = "A unit with that code already exists."
    if errors:
        raise UnitsError(errors)
    unit = Unit.objects.create(tenant=tenant, code=code, **texts)
    _create_pattern(unit, None, DEFAULT_CONTEXT, facts)  # a unit always has its default pattern
    return unit


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_unit(actor, tenant: Tenant, *, code, name, name_plural, symbol, int_digits, scale, step, min_value, max_value=None, grouping=False) -> Unit:
    """A new unit with its default pattern, in one transaction."""
    tenant, root = _begin(actor, tenant)
    unit = _create_unit_rows(tenant, code, name, name_plural, symbol, dict(int_digits=int_digits, scale=scale, step=step, min_value=min_value, max_value=max_value, grouping=grouping))
    access.record_audit("unit.create", actor=actor, tenant=tenant, node=root, after=_unit_snapshot(unit))
    return unit


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def update_unit(actor, tenant: Tenant, code, *, name, name_plural, symbol) -> Unit:
    """Change a unit's names and symbol. The code is the stable key and never changes."""
    tenant, root = _begin(actor, tenant)
    unit = Unit.objects.select_for_update().filter(tenant=tenant, code=code).first()
    if unit is None:
        raise UnknownUnit(f"Unknown unit {code!r}.")
    errors, facts = {}, {}
    for field, limit, value in (("name", 64, name), ("name_plural", 64, name_plural), ("symbol", 16, symbol)):
        try:
            facts[field] = _text(value, field, limit)
        except UnitsError as exc:
            errors.update(exc.errors)
    if errors:
        raise UnitsError(errors)
    before = _unit_snapshot(unit)
    for field, value in facts.items():
        setattr(unit, field, value)
    unit.updated_at = timezone.now()
    unit.save()
    after = _unit_snapshot(unit)
    if after != before:
        access.record_audit("unit.update", actor=actor, tenant=tenant, node=root, before=before, after=after)
    return unit


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_unit_active(actor, tenant: Tenant, code, active: bool) -> Unit:
    """Retire or restore a unit. A retired unit leaves the pickers and still resolves for the records that carry it."""
    tenant, root = _begin(actor, tenant)
    unit = Unit.objects.select_for_update().filter(tenant=tenant, code=code).first()
    if unit is None:
        raise UnknownUnit(f"Unknown unit {code!r}.")
    if unit.active == active:
        return unit
    if not active and Container.objects.filter(unit=unit, active=True).exists():
        raise UnitsError({"__all__": "Retire this unit's containers first."})
    unit.active, unit.updated_at = active, timezone.now()
    unit.save(update_fields=["active", "updated_at"])
    access.record_audit("unit.restore" if active else "unit.retire", actor=actor, tenant=tenant, node=root, before={"active": not active}, after={"active": active, "code": unit.code})
    return unit


def _check_default_amount(unit: Unit, box: Container | None, amount: Decimal) -> None:
    """The amount must fit the pattern the container resolves to for the fill context (a new container has none of its own yet)."""
    pattern = _resolve(unit, CONTAINER_DEFAULT_CONTEXT, box)
    why = _nonconformity(amount, pattern)
    if why:
        raise UnitsError({"default_amount": f"The amount is {why} for this container's pattern ({pattern.mask})."})


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_container(actor, tenant: Tenant, *, code, name, unit, default_amount) -> Container:
    """A container type holding a default amount of one unit. `unit` is the unit's code."""
    tenant, root = _begin(actor, tenant)
    errors = {}
    try:
        code = _code(code, "code", 32)
    except UnitsError as exc:
        errors.update(exc.errors)
    try:
        name = _text(name, "name", 64)
    except UnitsError as exc:
        errors.update(exc.errors)
    try:
        amount = _decimal(default_amount, "default_amount")
        if amount is not None and amount < 0:
            errors["default_amount"] = "The default amount cannot be negative."
    except UnitsError as exc:
        errors.update(exc.errors)
        amount = None
    unit_row = Unit.objects.filter(tenant=tenant, code=unit).first()
    if unit_row is None:
        errors["unit"] = "Choose a unit."
    elif not unit_row.active:
        errors["unit"] = "That unit is retired."
    if not errors and Container.objects.filter(tenant=tenant, code=code).exists():
        errors["code"] = "A container with that code already exists."
    if not errors:
        try:
            _check_default_amount(unit_row, None, amount)
        except UnitsError as exc:
            errors.update(exc.errors)
    if errors:
        raise UnitsError(errors)
    box = Container.objects.create(tenant=tenant, code=code, name=name, unit=unit_row, default_amount=amount)
    access.record_audit("container.create", actor=actor, tenant=tenant, node=root, after=_container_snapshot(box, unit_row.code))
    return box


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def update_container(actor, tenant: Tenant, code, *, name, default_amount) -> Container:
    """Change a container's name and default amount. Its code and its unit never change."""
    tenant, root = _begin(actor, tenant)
    box = Container.objects.select_for_update(of=("self",)).select_related("unit").filter(tenant=tenant, code=code).first()
    if box is None:
        raise UnknownContainer(f"Unknown container {code!r}.")
    errors = {}
    try:
        name = _text(name, "name", 64)
    except UnitsError as exc:
        errors.update(exc.errors)
    try:
        amount = _decimal(default_amount, "default_amount")
        if amount < 0:
            errors["default_amount"] = "The default amount cannot be negative."
    except UnitsError as exc:
        errors.update(exc.errors)
        amount = None
    if "default_amount" not in errors:
        try:
            _check_default_amount(box.unit, box, amount)
        except UnitsError as exc:
            errors.update(exc.errors)
    if errors:
        raise UnitsError(errors)
    before = _container_snapshot(box, box.unit.code)
    box.name, box.default_amount, box.updated_at = name, amount, timezone.now()
    box.save()
    after = _container_snapshot(box, box.unit.code)
    if after != before:
        access.record_audit("container.update", actor=actor, tenant=tenant, node=root, before=before, after=after)
    return box


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_container_active(actor, tenant: Tenant, code, active: bool) -> Container:
    tenant, root = _begin(actor, tenant)
    box = Container.objects.select_for_update(of=("self",)).select_related("unit").filter(tenant=tenant, code=code).first()
    if box is None:
        raise UnknownContainer(f"Unknown container {code!r}.")
    if box.active == active:
        return box
    if active and not box.unit.active:
        raise UnitsError({"__all__": "Restore the container's unit first."})
    box.active, box.updated_at = active, timezone.now()
    box.save(update_fields=["active", "updated_at"])
    access.record_audit("container.restore" if active else "container.retire", actor=actor, tenant=tenant, node=root, before={"active": not active}, after={"active": active, "code": box.code})
    return box


def _pattern_key(tenant: Tenant, context, unit, container) -> tuple[Unit, Container | None, str]:
    context = _code(context, "context", 32)
    unit_row = Unit.objects.filter(tenant=tenant, code=unit).first()
    if unit_row is None:
        raise UnitsError({"unit": "Choose a unit."})
    box = None
    if container:
        box = Container.objects.filter(tenant=tenant, code=container).first()
        if box is None:
            raise UnitsError({"container": "Choose a container."})
        if box.unit_id != unit_row.pk:
            raise UnitsError({"container": "The container must be measured in the pattern's unit."})
    return unit_row, box, context


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def save_pattern(actor, tenant: Tenant, *, context, unit, container=None, int_digits, scale, step, min_value, max_value=None, grouping=False) -> Pattern:
    """Create or replace the pattern for (context, unit[, container]); that key never changes. Narrowing a pattern is refused while a
    container default would stop fitting."""
    tenant, root = _begin(actor, tenant)
    unit_row, box, context = _pattern_key(tenant, context, unit, container)
    facts = _pattern_facts(dict(int_digits=int_digits, scale=scale, step=step, min_value=min_value, max_value=max_value, grouping=grouping))
    row = Pattern.objects.select_for_update(of=("self",)).filter(unit=unit_row, container=box, context=context).first()
    before = _pattern_row(row, unit_row.code, box.code if box else None) if row else None
    if row is None:
        row = _create_pattern(unit_row, box, context, facts)
    else:
        for field, value in facts.items():
            setattr(row, field, value)
        row.updated_at = timezone.now()
        row.save()
    if context in (CONTAINER_DEFAULT_CONTEXT, DEFAULT_CONTEXT):
        _guard_defaults(unit_row)
    after = _pattern_row(row, unit_row.code, box.code if box else None)
    if before != after:
        access.record_audit("pattern.update" if before else "pattern.create", actor=actor, tenant=tenant, node=root, before=before, after=after)
    return row


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def delete_pattern(actor, tenant: Tenant, *, context, unit, container=None) -> None:
    """Remove a pattern; resolution falls back as the rule says. A unit's default pattern cannot be deleted, and neither can a pattern whose
    removal would leave a container default that does not fit the pattern it would fall back to."""
    tenant, root = _begin(actor, tenant)
    unit_row, box, context = _pattern_key(tenant, context, unit, container)
    row = Pattern.objects.select_for_update(of=("self",)).filter(unit=unit_row, container=box, context=context).first()
    if row is None:
        return
    if box is None and context == DEFAULT_CONTEXT:
        raise UnitsError({"__all__": "A unit's default pattern cannot be deleted."})
    before = _pattern_row(row, unit_row.code, box.code if box else None)
    row.delete()
    if context in (CONTAINER_DEFAULT_CONTEXT, DEFAULT_CONTEXT):
        _guard_defaults(unit_row)
    access.record_audit("pattern.delete", actor=actor, tenant=tenant, node=root, before=before)


# --- the starter set ------------------------------------------------------------------------------------------------------
def starter_template() -> dict:
    """The generic reference set shipped as template data (starter.toml). It is only ever COPIED into an instance's own rows, which are
    ordinary rows from then on: this file is never read at request time and never changes an instance that has been adjusted."""
    return tomllib.loads(STARTER_PATH.read_text())


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def apply_starter(tenant: Tenant, actor=None) -> bool:
    """Copy the starter set into a tenant that has no units yet. Returns False (and changes nothing) once the tenant has any unit, so an
    instance that adjusted or retired a template row is never put back. With an actor: units.manage at the corporate node (the Units
    page). Without: the deploy-time command, where there is no one to authorize it (like bootstrap_tenant); still audited."""
    root = tenancy.root_of(tenant)
    if actor is not None:
        access.require_permission(actor, MANAGE, root)
    tenant = tenancy.lock_tenant(tenant.pk)
    if not tenant.is_active:
        raise UnitsError({"__all__": "The tenant is retired."})
    if Unit.objects.filter(tenant=tenant).exists():
        return False
    data = starter_template()
    patterns = data.get("patterns", [])
    for u in data["units"]:
        default = next(p for p in patterns if p["unit"] == u["code"] and p["context"] == DEFAULT_CONTEXT and not p.get("container"))
        _create_unit_rows(tenant, u["code"], u["name"], u["name_plural"], u["symbol"], default)
    for c in data.get("containers", []):
        unit = Unit.objects.get(tenant=tenant, code=c["unit"])
        Container.objects.create(tenant=tenant, code=_code(c["code"], "code", 32), name=_text(c["name"], "name", 64), unit=unit, default_amount=_decimal(c["default_amount"], "default_amount"))
    for p in patterns:
        if p["context"] == DEFAULT_CONTEXT and not p.get("container"):
            continue
        unit, box, context = _pattern_key(tenant, p["context"], p["unit"], p.get("container"))
        _create_pattern(unit, box, context, _pattern_facts(p))
    for unit in Unit.objects.filter(tenant=tenant):
        _guard_defaults(unit)
    access.record_audit("units.seed", actor=actor, tenant=tenant, node=root, after={"units": len(data["units"]), "containers": len(data.get("containers", [])), "patterns": len(patterns)})
    return True
