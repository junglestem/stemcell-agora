"""integrations seam (#204): integration-schema selection.

An adapter registers an `Integration` (its schema, and ONE way to read its staged rows) in `AppConfig.ready`, the way adapters already register their inventory readers
through the facts seam. The shell lists the registered integrations a viewer may read; when one is picked, `generate` hands the adapter's schema and the question to the model,
validates what it proposes (queries against the schema, the dashboard against the queries' fields), runs the queries through the adapter's `read` and returns the staged rows
with the schema's field metadata for the OpenUI canvas to render. A second integration is one more `register`; nothing here maps a business phrase to a field."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Callable, Mapping, Protocol

if TYPE_CHECKING:
    from .query import Query

from ..scope import Scope

from .contract import ShapeDrift, sample_problems, staged_problems
from .schema import Entity, Field, Relationship, Schema

__all__ = ["DOCUMENT", "Entity", "EntityRead", "Field", "INTEGRATION", "Integration", "Reader", "Relationship", "Schema", "ShapeDrift", "SourceProvider", "available", "catalog", "check_example", "generate", "get", "keys_of", "max_queries", "payload", "readable", "register", "register_provider", "reopen", "rerun", "sample_problems", "selection_cap", "staged_problems", "steer", "unregister"]  # the schema vocabulary is part of the seam: an adapter declares its schema with these


@dataclass(frozen=True)
class EntityRead:
    """What an adapter returns for one entity: its staged rows (as the poller wrote them) and where they came from: {ref, system, mode, state, observed_at, age_seconds,
    cadence_seconds, stale, error}, or None when nothing is staged yet."""

    rows: list[dict]
    source: dict | None
    total: int | None = None  # Query-aware readers report the count before their limit.


# `read(entity, scope)` is the whole of an integration's data access. It takes an entity name, never a query string, and an adapter implements it over its own staged facts
# (it must not stage, write or call out): the contract has no other verb, so there is nothing for a model to reach a write or a raw query through.
Reader = Callable[[str, Scope], EntityRead]


@dataclass(frozen=True)
class Integration:
    key: str  # the technical identifier: it travels in requests and stays behind the scenes, never shown to a person
    display_name: str  # what a person sees in the selector and the interpretation: "GitHub", never an adapter's module name or the key
    domain: str
    description: str
    schema: Schema
    read: Reader
    public: bool = False  # retained on the integration record; Moab no longer has a public reader
    demo: bool = False  # a DEMO twin of a real integration (#316): sandbox sample data, marked with the red "Demo" text overlay (#337) wherever its tile is drawn and never renamable (a display name cannot hide the marking)
    kind: str = "integration"  # "integration" (a registered adapter) or "document" (a viewer's uploaded file, #321): what a label says the data is
    sample: Mapping[str, tuple[dict, ...]] = field(default_factory=dict)  # the canonical sample (#362, WS1): per entity, a few rows in exactly the shape the poller stages, kept beside the schema (the adapter's `sample.py`) and held to both by `contract` (CI); empty only for a per-user document source, whose shape is read from the file
    can_read: Callable[[Scope], bool] | None = None  # a per-user source decides readability itself (its owner); a registered integration leaves it None and the domain scope decides
    read_query: Callable[[Query, Scope], EntityRead] | None = None
    self_serve: bool = False  # explicitly opt in to the public client intake catalog
    plain_label: str = ""
    plain_description: str = ""


INTEGRATION, DOCUMENT = "integration", "document"


class SourceProvider(Protocol):
    """A source of DYNAMIC integrations (#321): sources that come and go per user at run time (an uploaded document) and so cannot be registered once in `AppConfig.ready` like an adapter. The
    provider resolves a key to an `Integration` (with its own `can_read`) and lists the ones a viewer may read; everything downstream (generate, reopen, rerun, the prompt, the canvas) sees an
    ordinary `Integration`, so a document source is checked, read and rendered by exactly the path an adapter's is."""

    def get(self, key: str) -> Integration | None: ...

    def list(self, scope: Scope) -> list[Integration]: ...


_registered: dict[str, Integration] = {}
_providers: list[SourceProvider] = []

# THE SELECTION CAP (#285): how many data sources one question may be asked across. 0 is no cap: every source the viewer switches on is answered together. Setting it to 1 reverts to the
# one-source-at-a-time behaviour everywhere at once: the selector panel stops a second source going on (and trims a saved selection to the first), the question box sends one source, and
# `generate` itself refuses a selection above it, so multi-source answers are off at the seam even for a stale page. This constant is the whole reversion; nothing else needs touching.
SELECTION_CAP = 0


def _friendly(integration: Integration) -> bool:
    """A display name is words for a person: not empty, not padded, not the key, no underscore, not an adapter's module name."""
    name = integration.display_name
    return bool(name) and name == name.strip() and name != integration.key and "_" not in name and not name.lower().startswith("adapter")


def register(integration: Integration) -> None:
    if not _friendly(integration):
        raise ValueError(f"integration {integration.key!r}: display_name {integration.display_name!r} must be a friendly name (like 'GitHub'), not a technical identifier")
    _registered[integration.key] = integration


def unregister(key: str) -> None:
    _registered.pop(key, None)


def register_provider(provider: SourceProvider) -> None:
    """Add a provider of dynamic sources (#321), once, in the owning app's `AppConfig.ready` (a second call with the same provider is a no-op)."""
    if provider not in _providers:
        _providers.append(provider)


def get(key: str) -> Integration | None:
    found = _registered.get(key)
    if found is not None:
        return found
    for provider in _providers:
        found = provider.get(key)
        if found is not None:
            return found
    return None


def readable(integration: Integration, scope: Scope) -> bool:
    if integration.can_read is not None:
        return integration.can_read(scope)
    return scope.can_read(integration.domain)


def connection_labels(sources: list[Integration], scope: Scope) -> list[Integration]:
    from apps.commondata.services import integration_labels

    names = integration_labels({i.key: i.display_name for i in sources
                                if i.kind == INTEGRATION and i.key in scope.integration_keys})
    return [replace(i, display_name=names[i.key])
            if i.key in names and names[i.key] != i.display_name else i for i in sources]


@dataclass(frozen=True)
class MetadataScope:
    integration_keys: frozenset[str]


def catalog(scope: Scope | MetadataScope | None = None, *, dynamic: bool = False) -> list[Integration]:
    """Return declared schemas in registration order.

    A viewer scope applies read access and can include per-user sources with
    dynamic=True. A metadata scope selects registered integrations by key
    independently of reader availability. No scope returns all registrations.
    """
    if isinstance(scope, MetadataScope):
        return [i for i in _registered.values() if i.kind == INTEGRATION and i.key in scope.integration_keys]
    found = [i for i in _registered.values() if scope is None or readable(i, scope)]
    if dynamic and scope is not None:
        found += [i for provider in _providers for i in provider.list(scope)]
    return connection_labels(found, scope) if scope is not None else found


def available(scope: Scope) -> list[dict]:
    """The integrations this viewer may pick, for the dropdown: key (the option's value), display name (what it reads as) and a sentence. Ones outside the viewer's scope do not exist for them."""
    return [{"key": i.key, "display_name": i.display_name, "description": i.description, "demo": i.demo} for i in catalog(scope)]


def selection_cap() -> int:
    """The most data sources one question may span (0: no cap). The selector panel, the question box and `generate` all read this one value (`SELECTION_CAP`)."""
    return SELECTION_CAP


def keys_of(spec) -> str | list[str] | None:
    """The integration(s) a saved view's spec reads (#285): the list of keys for a view saved from a question over several selected integrations, else the one `integration` key."""
    if not isinstance(spec, dict):
        return None
    many = spec.get("integrations")
    return list(many) if isinstance(many, list) and len(many) > 1 else spec.get("integration")


def generate(question: str, key, scope: Scope, **kwargs):
    from . import generation

    return generation.generate(question, key, scope, **kwargs)


def payload(generation, scope: Scope) -> dict:
    from . import generation as generation_module

    return generation_module.payload(generation, scope)


def reopen(key: str, raw_queries, lang: str, summary: str, scope: Scope, *, execute: bool = True, board: bool = False):
    """A saved view opened again (#229): its stored queries and dashboard re-checked against the schema for this viewer and, with `execute`, read from the current staged rows. No model call, no write.
    With `board` a Stack the board library can draw is drawn as a board (#362, WS11: pinned views become boards)."""
    from . import generation as generation_module

    return generation_module.reopen(key, raw_queries, lang, summary, scope, execute=execute, board=board)


def rerun(key: str, raw_queries, lang: str, summary: str, params, scope: Scope, *, layout=None, board: bool = False):
    """A saved view re-run with the viewer's control choices applied as parameters of its bound query (#238): `(generation, accepted parameters)`. No model call, no write. `layout` (#362,
    WS10) is the viewer's own layout edits to a board, ops over the saved Lang, applied before the choices. `board` draws a Stack in its board form (#362, WS11)."""
    from . import generation as generation_module

    return generation_module.rerun(key, raw_queries, lang, summary, params, scope, layout=layout, board=board)


def steer(utterance: str, key: str, raw_queries, lang: str, summary: str, params: dict, layout: list, scope: Scope):
    """What a person said in the conversation, read as an edit to the board in front of them (#362, WS10): the board's state (choices, picks, layout) changes and the board is drawn again in place.
    One model call turns the words into edits the board's own description bounds; everything else is the re-run path (no query, no rebuild). Returns a `Steered`: `not_for_board` when the message
    is a question (nothing changed), `read` for "what is filtered?", `steered` with the generation to draw and the state to keep, or `refused` with the reason. Nothing is written."""
    from . import steering as steer_module

    return steer_module.steer(utterance, key, raw_queries, lang, summary, params, layout, scope)


def max_queries(sources: int = 1) -> int:
    """How many queries one generation may hold: up to `query.MAX_QUERIES` over the one integration the person picked, and `query.MULTI_MAX_QUERIES` when it is answered across several (#285)."""
    from . import query

    return query.MULTI_MAX_QUERIES if sources > 1 else query.MAX_QUERIES


def check_example(key, queries: list[dict], lang: str) -> tuple[list[dict], list[str]]:
    """An authored worked example held to the live declarations (the help guide, #239): (the queries as the person reads them, problems). The queries and the dashboard go through
    exactly the checks a model's reply does, against the integration's registered schema, so an example the schema has since outgrown is a problem here, never silently shown."""
    from . import generation

    keys = [key] if isinstance(key, str) else list(key)  # one integration's key, or the keys of a cross-integration example (#285)
    found = [get(k) for k in keys]
    for k, one in zip(keys, found):
        if one is None:
            return [], [f"integration {k!r} is not registered"]
    parsed, _, problems = generation._check({"queries": queries, "lang": lang}, found if len(found) > 1 else found[0], None)
    return [q.describe() for q in parsed], problems


def declaration_metadata_errors():
    errors = []
    for item in _registered.values():
        declarations = [(item.key, item)]
        for entity in item.schema.entities:
            path = f"{item.key}.{entity.name}"
            declarations.append((path, entity))
            declarations.extend((f"{path}.{field.name}", field) for field in entity.fields)
        declarations.extend((f"{item.key}: {relation.source} → {relation.target}", relation)
                            for relation in item.schema.relationships)
        for path, definition in declarations:
            for name in ("plain_label", "plain_description"):
                if not isinstance(getattr(definition, name, ""), str):
                    errors.append(f"{path}: {name} must be text.")
    return errors
