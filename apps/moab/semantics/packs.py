"""Authored lexicon packs: TOML files under `packs/`, one per domain.

A pack is DICTIONARY-FIRST (owner amendment to the #27 study). Its dictionary says what the integrated systems store: the fields,
the state values, what each means as stored. A THESAURUS sits on top of the dictionary: the business terms and synonyms ratified
onto dictionary entries and entities, the business meanings, and who acts on a state (the responder). Only language that maps to
stored data is in scope; a pack may also declare a term that does NOT map to stored data (`unstored`) so the answer to it is an
honest refusal rather than a guess.

Schema (version 1), every key checked, unknown keys rejected:

  version, pack, domain, description
  status         authored | declared_empty. A declared-empty pack (finance today) holds nothing but this declaration, and coverage says so
  entity_types   {type: {meaning}}                      the entity types this pack gives meaning to
  vocabularies   {name: {meaning, values: {value: meaning}}}
                 a domain's PRESENTATION vocabulary, held faithfully (owner ruling 2026-12-04: there is no universal state language)
  dictionary     [{id, entity_type, source, fact_kind, field, type, meaning, series?, unit?, values?}]
                 type is state | enum | number | text. A value is {value, meaning, maps?, responder?, badge?}: `badge` is the short label a view shows OPERATOR-level viewers beside the value
                 (public views never carry it); `maps` takes the source value into
                 a presentation vocabulary ({vocabulary: value}); a state field maps every value
  thesaurus      kind_words {type: [words]}, name_trim {type: [words]}, companions {type: [types]} (a kind word of one of those types, in the singular,
                 directly beside a name of the first type still names THAT entity: "the Thomaston airport scanner" is the airport, because an airport has
                 one scanner and its status row carries that level), concepts [{term, aliases, dictionary, meaning, binds?}] (`binds`: the entity type, or
                 list of types, a mention of the concept can be about, when that is not the dictionary entry's own type: outages are the estate's, and
                 an airport's, an aid's or a scanner's),
                 chart_words [words], unstored [{terms, reason}],
                 windows [{id, phrases? | pattern?}]   the named windows a question can say (today, yesterday, since this morning, since <time>, last week) and the
                 `lookback` pattern entry (any `<count> <unit>`, parsed, never listed). The ids are the query contract; the phrases are the only copy.
                 M2 registers them on M1's grammar (`windows.register`).
                 lookback {leads, default_series, default_log, units [{id, seconds, words}], named [{id, seconds}]}   the ONE declaration of the lookback grammar's
                 vocabulary (#167): the units a count may be of, the words that make a bare unit a count of one, the ids an exact span keeps in a stored view, and the
                 windows a component draws when the question names none. `semantics/windows.py` is the only reader.
                 buckets [{id, phrases}]   how a series is rolled up (auto, five minutes, fifteen minutes, an hour). `auto` has no phrase: it is the default.
                 roster_shapes [{question, kind | entities}]  the ENUMERATED whole-question shapes that bind a roster: a kind (every visible entity of that
                 type) or named entities; each shape is covered by a test (owner re-scope, 2026-12-04),
                 narrowing_words {type: [words]}  kind words that name only PART of a kind (a localizer is an aid, not every aid): they never bind the whole kind,
                 intents [{intent, words, meaning}]  the words that make a question a status, problems or hotspots question (Composer v2, M3: the closed grammar's
                 intent vocabulary, in the packs where Teach mode can propose to it, not in Python),
                 aspects [{aspect, words, meaning}]  perfect (has it been down: what happened over a window) or present (is it down: the latest state),
                 scopes [{scope, words, meaning}]  words that name the whole deployment (`anything`, `everything`)
  annotations    [{entity | (identifier, entity_type), meaning, synonyms?, responder?}]    authored meaning for one generated entity: named by id, or by an
                 identifier its own system gives it (an airport by its ICAO code: the generated ids are Grafana folder slugs a pack cannot know in advance).
                 An identifier no entity carries is not an error (the roster may not hold that airport yet); coverage reports it
  ambiguities    [{term, entities, ask, default?, unless?}]     a name that deliberately names more than one entity. `default` names the one entity the bare
                 name means when the question says nothing that picks another (a kind word beside the name still picks by kind); `unless` lists the words
                 that say the question is about another reading (`ci`, `merge`): with one of them present the name asks, as it does with no default
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .text import tokens

ENTITY_ID = re.compile(r"^[a-z]+:[a-z0-9][a-z0-9._-]*$")

PACKS_DIR = Path(__file__).resolve().parent / "packs"
SCHEMA_VERSION = 1
STATUSES = ("authored", "declared_empty")
FIELD_TYPES = ("state", "enum", "number", "text")
TOP_KEYS = frozenset({"version", "pack", "domain", "description", "status", "entity_types", "vocabularies", "dictionary", "thesaurus", "annotations", "ambiguities"})
DICT_KEYS = frozenset({"id", "entity_type", "source", "fact_kind", "field", "type", "meaning", "series", "unit", "values"})
VALUE_KEYS = frozenset({"value", "meaning", "maps", "responder", "badge"})
THESAURUS_KEYS = frozenset({"kind_words", "name_trim", "companions", "concepts", "chart_words", "unstored", "roster_shapes", "windows", "lookback", "buckets", "narrowing_words", "intents", "aspects", "scopes"})
INTENTS = ("status", "problems", "hotspots")   # the closed list: what a pack may declare words for (code routes on these names)
ASPECTS = ("perfect", "present")
SCOPES = ("deployment",)
VOCAB_KEYS = {"intents": ("intent", INTENTS), "aspects": ("aspect", ASPECTS), "scopes": ("scope", SCOPES)}
SHAPE_KEYS = frozenset({"question", "kind", "entities"})
WINDOW_KEYS = frozenset({"id", "phrases", "pattern"})
BUCKET_KEYS = frozenset({"id", "phrases"})
SPEECH_ID = re.compile(r"^[a-z][a-z0-9_]*$")
CONCEPT_KEYS = frozenset({"term", "aliases", "dictionary", "meaning", "binds"})
ANNOTATION_KEYS = frozenset({"entity", "identifier", "entity_type", "meaning", "synonyms", "responder"})
AMBIGUITY_KEYS = frozenset({"term", "entities", "ask"})
AMBIGUITY_OPTIONAL = frozenset({"default", "unless"})


class PackError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Pack:
    name: str
    raw: dict

    @property
    def status(self) -> str:
        return self.raw["status"]

    @property
    def domain(self) -> str:
        return self.raw["domain"]

    @property
    def entity_types(self) -> dict:
        return self.raw.get("entity_types", {})

    @property
    def vocabularies(self) -> dict:
        return self.raw.get("vocabularies", {})

    @property
    def dictionary(self) -> list:
        return self.raw.get("dictionary", [])

    @property
    def thesaurus(self) -> dict:
        return self.raw.get("thesaurus", {})

    @property
    def annotations(self) -> list:
        return self.raw.get("annotations", [])

    @property
    def ambiguities(self) -> list:
        return self.raw.get("ambiguities", [])


def _strings(value, where: str, problems: list[str], *, nonempty: bool = True) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value) or (nonempty and not value):
        problems.append(f"{where}: must be a {'non-empty ' if nonempty else ''}list of non-empty strings")
        return []
    return value


def _text(value, where: str, problems: list[str]) -> bool:
    if isinstance(value, str) and value.strip():
        return True
    problems.append(f"{where}: must be a non-empty string")
    return False


LOOKBACK_KEYS = frozenset({"leads", "default_series", "default_log", "units", "named"})
UNIT_KEYS = frozenset({"id", "seconds", "words"})
NAMED_KEYS = frozenset({"id", "seconds"})


def _lookback(item, where: str, windows, problems: list[str]) -> None:
    """The lookback vocabulary: units (an id, a positive span in seconds, the words that say it), the bare-unit leads, the ids an exact span keeps, and the two defaults."""
    if not isinstance(item, dict):
        problems.append(f"{where}: must be an object")
        return
    _unknown(item, LOOKBACK_KEYS, where, problems)
    _strings(item.get("leads"), f"{where}.leads", problems)
    units: dict[str, int] = {}
    words_seen: set[str] = set()
    if not isinstance(item.get("units"), list) or not item.get("units"):
        problems.append(f"{where}.units: must be a non-empty list")
    for i, unit in enumerate(item.get("units") or []):
        w = f"{where}.units[{i}]"
        if not isinstance(unit, dict):
            problems.append(f"{w}: must be an object")
            continue
        _unknown(unit, UNIT_KEYS, w, problems)
        ident, seconds = unit.get("id"), unit.get("seconds")
        if not _text(ident, f"{w}.id", problems) or not SPEECH_ID.match(ident) or "_" in ident:
            problems.append(f"{w}.id: must be a lowercase letters-only id")
            continue
        if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 1:
            problems.append(f"{w}.seconds: must be a positive whole number of seconds")
            continue
        if ident in units:
            problems.append(f"{w}.id: duplicate {ident!r}")
        units[ident] = seconds
        for word in _strings(unit.get("words"), f"{w}.words", problems):
            if word in words_seen:
                problems.append(f"{w}.words: {word!r} is said by two units")
            words_seen.add(word)
    named_ids: set[str] = set()
    for i, named in enumerate(item.get("named") or []):
        w = f"{where}.named[{i}]"
        if not isinstance(named, dict):
            problems.append(f"{w}: must be an object")
            continue
        _unknown(named, NAMED_KEYS, w, problems)
        ident, seconds = named.get("id"), named.get("seconds")
        if not _text(ident, f"{w}.id", problems) or not SPEECH_ID.match(ident):
            continue
        if ident in named_ids:
            problems.append(f"{w}.id: duplicate {ident!r}")
        named_ids.add(ident)
        if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 1:
            problems.append(f"{w}.seconds: must be a positive whole number of seconds")
    window_ids = {x.get("id") for x in windows if isinstance(x, dict)}
    if named_ids & window_ids:
        problems.append(f"{where}.named: {sorted(named_ids & window_ids)} are also window ids; an id names one window")
    if "lookback" not in window_ids:
        problems.append(f"{where}: declare the `lookback` entry in thesaurus.windows too (its pattern is how the phrase reads)")
    for key in ("default_series", "default_log"):
        if item.get(key) not in named_ids | window_ids:
            problems.append(f"{where}.{key}: {item.get(key)!r} is not a declared window id")


def _speech(items, where: str, allowed: frozenset, problems: list[str], *, phrases_optional: bool, empty_phrases: bool) -> None:
    """Window and bucket entries. A window names phrases, a pattern (`since <time>`), or both. A bucket always has `phrases`,
    which may be empty when the id is the unspoken default (`auto`)."""
    if not isinstance(items, list):
        problems.append(f"{where}: must be a list")
        return
    seen: set[str] = set()
    for i, item in enumerate(items):
        w = f"{where}[{i}]"
        if not isinstance(item, dict):
            problems.append(f"{w}: must be an object")
            continue
        _unknown(item, allowed, w, problems)
        ident = item.get("id")
        if not _text(ident, f"{w}.id", problems):
            continue
        if not SPEECH_ID.match(ident):
            problems.append(f"{w}.id: {ident!r} must be a lowercase id")
        if ident in seen:
            problems.append(f"{w}.id: duplicate {ident!r}")
        seen.add(ident)
        if phrases_optional:
            if "phrases" not in item and "pattern" not in item:
                problems.append(f"{w}: needs phrases or a pattern")
            if "phrases" in item:
                _strings(item["phrases"], f"{w}.phrases", problems)
            if "pattern" in item:
                _text(item.get("pattern"), f"{w}.pattern", problems)
        elif "phrases" not in item:
            problems.append(f"{w}.phrases: must be a list of strings")
        else:
            _strings(item["phrases"], f"{w}.phrases", problems, nonempty=not empty_phrases)


def _unknown(obj: dict, allowed: frozenset, where: str, problems: list[str]) -> None:
    extra = sorted(set(obj) - allowed)
    if extra:
        problems.append(f"{where}: unknown key(s) {extra}")


def validate(raw, name: str = "pack") -> list[str]:
    """Schema problems of one pack (empty when it is sound). Structure only: whether the pack agrees with the generated inventory
    is the merge's business (`merge.py`), because that needs the adapters."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        return [f"{name}: a pack must be a table"]
    where = name
    _unknown(raw, TOP_KEYS, where, problems)
    if raw.get("version") != SCHEMA_VERSION:
        problems.append(f"{where}: version must be {SCHEMA_VERSION}")
    for key in ("pack", "domain", "description"):
        _text(raw.get(key), f"{where}.{key}", problems)
    if raw.get("pack") != name and isinstance(raw.get("pack"), str):
        problems.append(f"{where}: `pack` ({raw['pack']!r}) must equal the file name ({name!r})")
    status = raw.get("status")
    if status not in STATUSES:
        problems.append(f"{where}.status: must be one of {list(STATUSES)}")
    body = {k: raw.get(k) for k in ("entity_types", "vocabularies", "dictionary", "thesaurus", "annotations", "ambiguities")}
    if status == "declared_empty":
        filled = sorted(k for k, v in body.items() if v)
        if filled:
            problems.append(f"{where}: a declared_empty pack holds nothing but its declaration; remove {filled}")
        return problems
    types = raw.get("entity_types")
    if not isinstance(types, dict) or not types:
        problems.append(f"{where}.entity_types: an authored pack gives meaning to at least one entity type")
        types = {}
    for etype, spec in types.items():
        if not isinstance(spec, dict) or set(spec) != {"meaning"} or not _text(spec.get("meaning"), f"{where}.entity_types.{etype}.meaning", problems):
            problems.append(f"{where}.entity_types.{etype}: must be {{\"meaning\": text}}")
    vocabularies = raw.get("vocabularies", {})
    if not isinstance(vocabularies, dict):
        problems.append(f"{where}.vocabularies: must be an object")
        vocabularies = {}
    for vname, spec in vocabularies.items():
        ok = isinstance(spec, dict) and set(spec) == {"meaning", "values"} and isinstance(spec.get("values"), dict) and spec["values"]
        if not ok or not all(isinstance(m, str) and m.strip() for m in spec["values"].values()):
            problems.append(f"{where}.vocabularies.{vname}: must be {{meaning, values: {{value: meaning}}}} with at least one value")
    ids: set[str] = set()
    dictionary = raw.get("dictionary", [])
    if not isinstance(dictionary, list) or not dictionary:
        problems.append(f"{where}.dictionary: an authored pack is dictionary-first; it needs entries")
        dictionary = []
    for i, entry in enumerate(dictionary):
        w = f"{where}.dictionary[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{w}: must be an object")
            continue
        w = f"{where}.dictionary[{entry.get('id', i)}]"
        _unknown(entry, DICT_KEYS, w, problems)
        for key in ("id", "entity_type", "source", "fact_kind", "field", "meaning"):
            _text(entry.get(key), f"{w}.{key}", problems)
        if entry.get("id") in ids:
            problems.append(f"{w}: duplicate dictionary id")
        ids.add(entry.get("id"))
        if entry.get("entity_type") not in types:
            problems.append(f"{w}.entity_type: {entry.get('entity_type')!r} is not an entity type of this pack")
        ftype = entry.get("type")
        if ftype not in FIELD_TYPES:
            problems.append(f"{w}.type: must be one of {list(FIELD_TYPES)}")
        if "series" in entry and not isinstance(entry["series"], bool):
            problems.append(f"{w}.series: must be true or false")
        values = entry.get("values", [])
        if ftype in ("state", "enum") and (not isinstance(values, list) or not values):
            problems.append(f"{w}.values: a {ftype} field lists the values it can hold")
        if ftype not in ("state", "enum") and values:
            problems.append(f"{w}.values: only a state or enum field has values")
        seen: set[str] = set()
        for j, v in enumerate(values if isinstance(values, list) else []):
            wv = f"{w}.values[{j}]"
            if not isinstance(v, dict):
                problems.append(f"{wv}: must be an object")
                continue
            _unknown(v, VALUE_KEYS, wv, problems)
            _text(v.get("value"), f"{wv}.value", problems)
            _text(v.get("meaning"), f"{wv}.meaning", problems)
            if v.get("value") in seen:
                problems.append(f"{wv}: duplicate value {v.get('value')!r}")
            seen.add(v.get("value"))
            maps = v.get("maps", {})
            if ftype == "state" and not maps:
                problems.append(f"{wv}: a state value must map into a presentation vocabulary (`maps`)")
            if not isinstance(maps, dict):
                problems.append(f"{wv}.maps: must be an object")
                continue
            if maps and ftype != "state":
                problems.append(f"{wv}.maps: only a state field maps its values")
            if "responder" in v:
                _text(v["responder"], f"{wv}.responder", problems)
            if "badge" in v:
                _text(v["badge"], f"{wv}.badge", problems)
    thesaurus = raw.get("thesaurus", {})
    if not isinstance(thesaurus, dict):
        problems.append(f"{where}.thesaurus: must be an object")
        thesaurus = {}
    _unknown(thesaurus, THESAURUS_KEYS, f"{where}.thesaurus", problems)
    for key in ("kind_words", "name_trim", "narrowing_words"):
        group = thesaurus.get(key, {})
        if not isinstance(group, dict):
            problems.append(f"{where}.thesaurus.{key}: must be an object")
            continue
        for etype, words in group.items():
            if etype not in types:
                problems.append(f"{where}.thesaurus.{key}.{etype}: not an entity type of this pack")
            _strings(words, f"{where}.thesaurus.{key}.{etype}", problems)
    companions = thesaurus.get("companions", {})
    if not isinstance(companions, dict):
        problems.append(f"{where}.thesaurus.companions: must be an object")
        companions = {}
    for etype, others in companions.items():
        if etype not in types:
            problems.append(f"{where}.thesaurus.companions.{etype}: not an entity type of this pack")
        for other in _strings(others, f"{where}.thesaurus.companions.{etype}", problems):
            if other not in types:
                problems.append(f"{where}.thesaurus.companions.{etype}: {other!r} is not an entity type of this pack")
    if "chart_words" in thesaurus:
        _strings(thesaurus["chart_words"], f"{where}.thesaurus.chart_words", problems)
    if "windows" in thesaurus:
        _speech(thesaurus["windows"], f"{where}.thesaurus.windows", WINDOW_KEYS, problems, phrases_optional=True, empty_phrases=False)
    if "lookback" in thesaurus:
        _lookback(thesaurus["lookback"], f"{where}.thesaurus.lookback", thesaurus.get("windows", []), problems)
    if "buckets" in thesaurus:
        _speech(thesaurus["buckets"], f"{where}.thesaurus.buckets", BUCKET_KEYS, problems, phrases_optional=False, empty_phrases=True)
    for i, concept in enumerate(thesaurus.get("concepts", [])):
        w = f"{where}.thesaurus.concepts[{i}]"
        if not isinstance(concept, dict):
            problems.append(f"{w}: must be an object")
            continue
        _unknown(concept, CONCEPT_KEYS, w, problems)
        for key in ("term", "dictionary", "meaning"):
            _text(concept.get(key), f"{w}.{key}", problems)
        if "aliases" in concept:
            _strings(concept["aliases"], f"{w}.aliases", problems)
        if "binds" in concept:
            binds = [concept["binds"]] if isinstance(concept["binds"], str) else _strings(concept["binds"], f"{w}.binds", problems)
            for b in binds:
                if b not in types:
                    problems.append(f"{w}.binds: {b!r} is not an entity type of this pack")
        if concept.get("dictionary") not in ids:
            problems.append(f"{w}.dictionary: {concept.get('dictionary')!r} is not a dictionary entry (a term must map to stored data)")
    for i, item in enumerate(thesaurus.get("unstored", [])):
        w = f"{where}.thesaurus.unstored[{i}]"
        if not isinstance(item, dict) or set(item) != {"terms", "reason"}:
            problems.append(f"{w}: must be {{terms, reason}}")
            continue
        _strings(item["terms"], f"{w}.terms", problems)
        _text(item["reason"], f"{w}.reason", problems)
    for key, (field_name, allowed) in VOCAB_KEYS.items():
        for i, entry in enumerate(thesaurus.get(key, [])):
            w = f"{where}.thesaurus.{key}[{i}]"
            if not isinstance(entry, dict) or set(entry) != {field_name, "words", "meaning"}:
                problems.append(f"{w}: must be {{{field_name}, words, meaning}}")
                continue
            if entry[field_name] not in allowed:
                problems.append(f"{w}.{field_name}: must be one of {list(allowed)}")
            _text(entry["meaning"], f"{w}.meaning", problems)
            for word in _strings(entry["words"], f"{w}.words", problems):
                if not tokens(word):
                    problems.append(f"{w}.words: {word!r} has no letters or digits")
    narrowing = thesaurus.get("narrowing_words", {})
    for etype, words in (narrowing.items() if isinstance(narrowing, dict) else []):
        kind_words = {tokens(x) for x in (thesaurus.get("kind_words", {}).get(etype, []) if isinstance(thesaurus.get("kind_words", {}), dict) else [])}
        for word in words if isinstance(words, list) else []:
            if isinstance(word, str) and tokens(word) not in kind_words:
                problems.append(f"{where}.thesaurus.narrowing_words.{etype}: {word!r} is not one of that type's kind_words (a narrowing word is a kind word that names part of the kind)")
    shapes_seen: set = set()
    for i, shape in enumerate(thesaurus.get("roster_shapes", [])):
        w = f"{where}.thesaurus.roster_shapes[{i}]"
        if not isinstance(shape, dict):
            problems.append(f"{w}: must be an object")
            continue
        _unknown(shape, SHAPE_KEYS, w, problems)
        if _text(shape.get("question"), f"{w}.question", problems):
            if not tokens(shape["question"]):
                problems.append(f"{w}.question: has no letters or digits")
            if tokens(shape["question"]) in shapes_seen:
                problems.append(f"{w}.question: duplicate shape")
            shapes_seen.add(tokens(shape["question"]))
        if ("kind" in shape) == ("entities" in shape):
            problems.append(f"{w}: name exactly one of `kind` (a whole kind) or `entities` (named entity ids)")
        if "kind" in shape and shape["kind"] not in types:
            problems.append(f"{w}.kind: {shape['kind']!r} is not an entity type of this pack")
        if "entities" in shape:
            for entity in _strings(shape["entities"], f"{w}.entities", problems):
                if not ENTITY_ID.match(entity) or entity.split(":", 1)[0] not in types:
                    problems.append(f"{w}.entities: {entity!r} is not an entity id of a type this pack covers")
    annotated: set = set()
    for i, ann in enumerate(raw.get("annotations", [])):
        w = f"{where}.annotations[{i}]"
        if not isinstance(ann, dict):
            problems.append(f"{w}: must be an object")
            continue
        _unknown(ann, ANNOTATION_KEYS, w, problems)
        entity = ann.get("entity")
        if "identifier" in ann or "entity_type" in ann:
            if "entity" in ann or not (_text(ann.get("identifier"), f"{w}.identifier", problems) and tokens(ann["identifier"])):
                problems.append(f"{w}: name the entity by `entity` OR by `identifier` with its `entity_type`, not both")
            if ann.get("entity_type") not in types:
                problems.append(f"{w}.entity_type: {ann.get('entity_type')!r} is not an entity type this pack covers")
            else:
                ident = (ann["entity_type"], tokens(ann.get("identifier", "")))
                if ident in annotated:
                    problems.append(f"{w}.identifier: {ann.get('identifier')!r} is annotated twice")
                annotated.add(ident)
        elif not isinstance(entity, str) or not ENTITY_ID.match(entity):
            problems.append(f"{w}.entity: {entity!r} is not an entity id (type:slug)")
        else:
            if entity.split(":", 1)[0] not in types:
                problems.append(f"{w}.entity: {entity!r} is not of an entity type this pack covers")
            if entity in annotated:
                problems.append(f"{w}.entity: {entity!r} is annotated twice")
            annotated.add(entity)
        _text(ann.get("meaning"), f"{w}.meaning", problems)
        if "synonyms" in ann:
            for synonym in _strings(ann["synonyms"], f"{w}.synonyms", problems):
                if not tokens(synonym):
                    problems.append(f"{w}.synonyms: {synonym!r} has no letters or digits")
        if "responder" in ann:
            _text(ann["responder"], f"{w}.responder", problems)
    for i, amb in enumerate(raw.get("ambiguities", [])):
        w = f"{where}.ambiguities[{i}]"
        if not isinstance(amb, dict) or not AMBIGUITY_KEYS <= set(amb) or set(amb) - AMBIGUITY_KEYS - AMBIGUITY_OPTIONAL:
            problems.append(f"{w}: must be {{term, entities, ask}} and may add `default`")
            continue
        _text(amb["term"], f"{w}.term", problems)
        _text(amb["ask"], f"{w}.ask", problems)
        members = _strings(amb["entities"], f"{w}.entities", problems)
        if len(set(members)) < 2:
            problems.append(f"{w}.entities: an ambiguity names at least two different entities")
        for entity in members:
            if not ENTITY_ID.match(entity):
                problems.append(f"{w}.entities: {entity!r} is not an entity id (type:slug)")
        if "default" in amb and amb["default"] not in members:
            problems.append(f"{w}.default: must be one of the entities the ambiguity names")
        if "unless" in amb:
            for word in _strings(amb["unless"], f"{w}.unless", problems):
                if not tokens(word):
                    problems.append(f"{w}.unless: {word!r} has no letters or digits")
            if "default" not in amb:
                problems.append(f"{w}.unless: only qualifies a `default`")
    return problems


def load(path: Path) -> Pack:
    path = Path(path)
    try:
        with path.open("rb") as stream:
            raw = tomllib.load(stream)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise PackError([f"{path.name}: not valid TOML ({exc})"])
    problems = validate(raw, path.stem)
    if problems:
        raise PackError(problems)
    return Pack(path.stem, raw)


def load_all(directory: Path = PACKS_DIR) -> tuple[Pack, ...]:
    """Every pack in the directory, validated. Raises PackError listing every problem in every file."""
    packs, problems = [], []
    for path in sorted(Path(directory).glob("*.toml")):
        try:
            packs.append(load(path))
        except PackError as exc:
            problems.extend(exc.problems)
    if problems:
        raise PackError(problems)
    return tuple(packs)


@lru_cache(maxsize=1)
def shipped() -> tuple[Pack, ...]:
    """The packs in the repo, loaded once (they are files in the repo; a change ships with a deploy)."""
    return load_all()
