"""An integration's schema: the entities, fields and relationships its adapter stages. Declared by the adapter, beside the code that stages the rows, and fed to the model
verbatim with the question. It is data about SHAPE only (names, types, a sentence of meaning from the vendor's own reference); it carries no rule that maps a business phrase
to a field. That mapping is the model's job, and what it proposes is checked against this schema before anything runs or renders (#204: no semantic pack, no lexicon)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

TYPES = ("string", "decimal", "integer", "date", "boolean", "enum")
NUMERIC = ("decimal", "integer")
NAME = re.compile(r"^[a-z_]{1,40}$")  # letters and underscores only: names travel inside Lang, which carries no digits


class OriginKind(StrEnum):
    SOURCE = "source"
    RENAMED = "renamed"
    DERIVED = "derived"
    LOOKUP = "lookup"
    FALLBACK = "fallback"
    BOOKKEEPING = "bookkeeping"


@dataclass(frozen=True)
class Origin:
    kind: OriginKind
    detail: str

    def __post_init__(self):
        if not isinstance(self.kind, OriginKind) or self.kind == OriginKind.SOURCE or not self.detail.strip():
            raise ValueError("An explicit origin must name a non-source kind and provide its detail.")


@dataclass(frozen=True)
class Field:
    name: str
    type: str
    description: str
    values: tuple[str, ...] = ()  # an enum's whole vocabulary
    ref: str = ""  # "entity.field" this field points at, when it names a record of another entity
    plain_label: str = ""
    plain_description: str = ""
    origin: Origin | None = None

    def __post_init__(self):
        if not NAME.match(self.name):
            raise ValueError(f"field name {self.name!r} must be lowercase letters and underscores")
        if self.type not in TYPES:
            raise ValueError(f"field {self.name}: type must be one of {TYPES}")
        if (self.type == "enum") != bool(self.values):
            raise ValueError(f"field {self.name}: an enum lists its values, and only an enum does")


@dataclass(frozen=True)
class Entity:
    name: str
    description: str
    fields: tuple[Field, ...]
    currency_field: str = ""  # the field naming the currency of this entity's decimal amounts: amounts are never added across currencies
    plain_label: str = ""
    plain_description: str = ""
    dataset: str = ""  # Staged read-model dataset, when declared.

    def __post_init__(self):
        if not NAME.match(self.name):
            raise ValueError(f"entity name {self.name!r} must be lowercase letters and underscores")
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError(f"entity {self.name}: duplicate field names")
        if self.currency_field and self.currency_field not in names:
            raise ValueError(f"entity {self.name}: currency_field {self.currency_field!r} is not a field")

    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)


@dataclass(frozen=True)
class Relationship:
    source: str  # "entity.field"
    target: str  # "entity.field" (or "entity" for a derivation)
    description: str
    plain_description: str = ""


@dataclass(frozen=True)
class Schema:
    entities: tuple[Entity, ...]
    relationships: tuple[Relationship, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)  # caveats about the data itself that a reader must know (what is and is not staged)

    def __post_init__(self):
        names = [e.name for e in self.entities]
        if len(set(names)) != len(names):
            raise ValueError("duplicate entity names")
        for e in self.entities:
            for f in e.fields:
                if f.ref and not self._resolves(f.ref):
                    raise ValueError(f"{e.name}.{f.name}: ref {f.ref!r} is not an entity.field of this schema")
        for r in self.relationships:
            for end in (r.source, r.target):
                if not self._resolves(end, allow_entity=True):
                    raise ValueError(f"relationship end {end!r} is not in this schema")

    def _resolves(self, path: str, *, allow_entity: bool = False) -> bool:
        entity, dot, name = path.partition(".")
        found = self.entity(entity)
        if found is None:
            return False
        return found.field(name) is not None if dot else allow_entity

    def entity(self, name: str) -> Entity | None:
        return next((e for e in self.entities if e.name == name), None)

    def describe(self, sample: dict | None = None) -> dict:
        """The schema as the model reads it, and as the canvas is told which fields exist and what type they are. With the integration's canonical sample (#362, WS1), each entity also
        carries `example_row`: one row in exactly the shape the poller stages, so a visual binds to fields the staged rows really have (OpenDashboards' `SourceTool.output`)."""
        return {
            "entities": [{
                "name": e.name, "description": e.description, "currency_field": e.currency_field or None,
                **({"example_row": sample[e.name][0]} if sample and sample.get(e.name) else {}),
                "fields": [
                    {"name": f.name, "type": f.type, "description": f.description, **({"values": list(f.values)} if f.values else {}), **({"ref": f.ref} if f.ref else {})}
                    for f in e.fields
                ],
            } for e in self.entities],
            "relationships": [{"from": r.source, "to": r.target, "description": r.description} for r in self.relationships],
            "notes": list(self.notes),
        }
