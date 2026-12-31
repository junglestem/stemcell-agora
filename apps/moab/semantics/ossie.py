"""Compile one integration pack's wiki into Apache Ossie YAML.

The wiki for a pack is the source of descriptions, preferred labels, synonyms, and any
broader or narrower relation or standard-term alignment the page states. A pack prepared with the
GitHub and Analytics pilots sits at ``integrations/<integration>/wiki``. A pack prepared after the
Fluid Contextual Ontology amendment sits in its department folder,
``integrations/<department>/<integration>/wiki``. The read catalog
(``apps.moab.read_models.staged.CATALOG_SURFACES``) is the check that every emitted dataset and field is one this codebase
stages. The YAML is an export, produced when asked, and is not a second copy to maintain.

The document is an Ossie semantic model at core spec ``0.3.0.dev0``: ``version``, ``name`` and ``datasets`` at the
root, which is the shape Auto Ontology imports. Alternate labels also sit on ``ai_context.synonyms``. The SKOS shape
(preferred label, alternate labels, broader and narrower) and a borrowed alignment IRI are vendor data under
``nonportable_extensions``, which is where Ossie keeps keys the core schema does not define. This module parses the
subset of YAML it writes (double-quoted scalars, maps and lists). A pack that omits a catalog dataset's wiki page, or
omits a term's preferred label, fails here, with the page named.
"""
from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from apps.moab.read_models import staged

from .wiki_pack import (
    INTEGRATIONS,
    OssieError as OssieError,
    _NAME,
    parse_dataset as _parse_dataset,
    _parse_index,
    locate_pack as locate_pack,
    pack_directories as pack_directories,
    prepared_packs as prepared_packs,
)

OSSIE_VERSION = "0.3.0.dev0"
DATATYPE = {"string": "String", "integer": "Integer", "decimal": "Decimal", "boolean": "Boolean", "date": "Date"}
GAP_STATUSES = ("later", "no_public_docs", "auth_walled", "docs_too_thin")
COVERAGE = INTEGRATIONS / "coverage.toml"
_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Gap:
    integration: str
    status: str
    reason: str


def catalog(integration: str) -> dict[str, dict]:
    """The read catalog for one integration: entity, collector dataset, and each field's Ossie type and payload path.

    ``source_record`` is the collector's record key. The read model adds it beside the payload projection.
    """
    surface = staged.CATALOG_SURFACES.get(integration)
    if surface is None:
        raise OssieError([f"{integration}: not in the read catalog"])
    found = {}
    for entity, (dataset, spec) in surface.items():
        fields = {"source_record": ("String", "source_record")}
        for field, path in staged._fields(spec):
            datatype = DATATYPE.get(field.type)
            if datatype is None:
                raise OssieError([f"{integration}.{entity}.{field.name}: catalog type {field.type!r} has no Ossie datatype"])
            fields[field.name] = (datatype, path)
        found[entity] = {"dataset": dataset, "fields": fields}
    return found


def gaps(path: Path | None = None) -> tuple[Gap, ...]:
    """The gap list: every staged integration this pilot did not pack, with why."""
    file = path or COVERAGE
    try:
        raw = tomllib.loads(file.read_text())
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise OssieError([f"{file.name}: {exc}"]) from exc
    if set(raw) != {"gap"} or not isinstance(raw.get("gap"), list):
        raise OssieError([f"{file.name}: expected a gap list and nothing else"])
    seen, problems = set(), []
    for index, row in enumerate(raw["gap"], start=1):
        where = f"{file.name} row {index}"
        if not isinstance(row, dict) or set(row) != {"integration", "status", "reason"}:
            problems.append(f"{where}: needs integration, status and reason")
            continue
        integration, status, reason = row["integration"], row["status"], row["reason"]
        if not isinstance(integration, str) or not _NAME.match(integration):
            problems.append(f"{where}: integration must be a staged key")
        elif integration in seen:
            problems.append(f"{where}: {integration} is repeated")
        else:
            seen.add(integration)
        if status not in GAP_STATUSES:
            problems.append(f"{where}: status must be one of {', '.join(GAP_STATUSES)}")
        if not isinstance(reason, str) or not reason.strip():
            problems.append(f"{where}: reason is empty")
    if problems:
        raise OssieError(problems)
    return tuple(Gap(row["integration"], row["status"], row["reason"].strip()) for row in raw["gap"])


def coverage_problems(registry_keys) -> list[str]:
    """A staged integration with neither a pack nor a gap-list row, or a row that names nothing staged."""
    try:
        prepared = set(prepared_packs(INTEGRATIONS))
        covered = {gap.integration for gap in gaps()}
    except OssieError as exc:
        return exc.problems
    problems = []
    keys = set(registry_keys)
    for key in sorted(keys):
        if key in prepared and key in covered:
            problems.append(f"{key}: prepared and also on the gap list")
        elif key not in prepared and key not in covered:
            problems.append(f"{key}: no pack and no gap-list row")
    for key in sorted(covered - keys):
        problems.append(f"{key}: gap-list row is not a staged integration")
    for key in sorted(prepared - keys):
        problems.append(f"{key}: pack is not a staged integration")
    return problems


def emit(integration: str, pack_dir: Path | None = None) -> str:
    """Compile one pack's wiki to Ossie YAML. Raises OssieError naming every problem it finds."""
    if not isinstance(integration, str) or not _NAME.match(integration):
        raise OssieError([f"{integration!r}: not an integration key"])
    fields = catalog(integration)
    root = Path(pack_dir) if pack_dir is not None else locate_pack(integration, INTEGRATIONS)
    problems = []
    pin = root / "raw" / "PIN.txt"
    if not pin.is_file() or "API version:" not in pin.read_text():
        problems.append(f"{integration}: raw/PIN.txt must record the vendor doc version")
    index_path = root / "wiki" / "index.md"
    if not index_path.is_file():
        problems.append(f"{integration}: wiki page index.md is missing")
        raise OssieError(problems)
    pages = sorted(path for path in (root / "wiki").glob("*.md"))
    expected = {entity: root / "wiki" / f"{entity}.md" for entity in fields}
    for entity, path in expected.items():
        if not path.is_file():
            problems.append(f"{integration}: wiki page {entity}.md is missing")
    for path in pages:
        if path.name != "index.md" and path.stem not in fields:
            problems.append(f"{integration}: wiki page {path.name} is not a read-catalog dataset")
    if problems:
        raise OssieError(problems)
    term, notes = _parse_index(index_path.read_text(), integration)
    datasets = []
    for entity, info in fields.items():
        page, field_terms, page_notes = _parse_dataset(expected[entity].read_text(), entity, info["fields"])
        datasets.append(_dataset(integration, entity, info, page, field_terms, page_notes))
    document = {
        "version": OSSIE_VERSION,
        "name": integration,
        "description": term.description,
        "ai_context": _context(term, notes),
        "nonportable_extensions": _extensions(term),
        "datasets": datasets,
    }
    text = dump(document)
    try:
        parsed = loads(text)
    except OssieError as exc:
        raise OssieError([f"{integration}: emitter produced YAML that does not parse ({exc})"]) from exc
    if parsed != document:
        raise OssieError([f"{integration}: emitter produced YAML that does not round-trip"])
    return text


def _dataset(integration, entity, info, term, field_terms, notes):
    fields = []
    for name, (datatype, path) in info["fields"].items():
        field = field_terms[name]
        fields.append({
            "name": name,
            "description": field.description,
            "datatype": datatype,
            "expression": {"sql": path},
            "ai_context": _context(field, ""),
            "nonportable_extensions": _extensions(field),
        })
    return {
        "name": entity,
        "source": f"staged.{integration}.{info['dataset']}",
        "description": term.description,
        "primary_key": ["source_record"],
        "ai_context": _context(term, notes),
        "nonportable_extensions": _extensions(term),
        "fields": fields,
    }


def _context(term, notes):
    context = {"synonyms": list(term.synonyms)}
    if notes:
        context["instructions"] = notes
    return context


def _alignment_vendor(alignment):
    if alignment.startswith("https://spec.edmcouncil.org/fibo/"):
        return "FIBO"
    if alignment.startswith("https://purl.org/dc/terms/"):
        return "Dublin Core"
    return "Schema.org"


def _extensions(term):
    data = {"prefLabel": term.preferred, "altLabel": list(term.synonyms)}
    if term.broader:
        data["broader"] = list(term.broader)
    if term.narrower:
        data["narrower"] = list(term.narrower)
    blocks = [{"vendor_name": "SKOS", "data": data}]
    if term.alignment:
        blocks.append({"vendor_name": _alignment_vendor(term.alignment), "data": {"term": term.alignment}})
    return blocks


def dump(value) -> str:
    """YAML for the documents this module builds. Every scalar is a double-quoted JSON string."""
    return _dump(value, 0) + "\n"


def loads(text: str):
    """Parse YAML this module dumped. Anything else fails."""
    if not isinstance(text, str) or not text.endswith("\n"):
        raise OssieError(["YAML must end with a newline"])
    lines = text.splitlines()
    if not lines:
        raise OssieError(["YAML is empty"])
    try:
        value, index = _parse_map(lines, 0, 0)
    except OssieError:
        raise
    except Exception as exc:
        raise OssieError([f"YAML does not parse ({exc})"]) from exc
    if index != len(lines):
        raise OssieError([f"YAML has trailing text at line {index + 1}"])
    return value


def _dump(value, level):
    pad = "  " * level
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if isinstance(item, dict):
                lines.append(f"{pad}{key}:")
                lines.append(_dump(item, level + 1))
            elif isinstance(item, list):
                lines.append(f"{pad}{key}:")
                lines.append(_dump_list(item, level + 1))
            else:
                lines.append(f"{pad}{key}: {_scalar(item)}")
        return "\n".join(lines)
    raise OssieError(["YAML value must be a map or a list"])


def _dump_list(items, level):
    pad = "  " * level
    lines = []
    for item in items:
        if isinstance(item, dict):
            first = True
            for key, child in item.items():
                prefix = f"{pad}- " if first else f"{pad}  "
                first = False
                if isinstance(child, dict):
                    lines.append(f"{prefix}{key}:")
                    lines.append(_dump(child, level + 2))
                elif isinstance(child, list):
                    lines.append(f"{prefix}{key}:")
                    lines.append(_dump_list(child, level + 2))
                else:
                    lines.append(f"{prefix}{key}: {_scalar(child)}")
        else:
            lines.append(f"{pad}- {_scalar(item)}")
    return "\n".join(lines)


def _scalar(value):
    if not isinstance(value, str):
        raise OssieError([f"YAML scalar must be text, not {type(value).__name__}"])
    return json.dumps(value, ensure_ascii=False)


def _parse_map(lines, index, level):
    mapping = {}
    while index < len(lines):
        indent = _indent(lines[index])
        if indent < level:
            break
        if indent != level or lines[index].lstrip().startswith("- "):
            raise OssieError([f"YAML line {index + 1} is not a map entry"])
        key, rest = _split_key(lines[index].strip(), index)
        if key in mapping:
            raise OssieError([f"YAML line {index + 1} repeats {key}"])
        if rest == "":
            index += 1
            if index >= len(lines):
                raise OssieError([f"YAML line {index} ends after {key}"])
            if lines[index].lstrip().startswith("- "):
                mapping[key], index = _parse_list(lines, index, level + 1)
            else:
                mapping[key], index = _parse_map(lines, index, level + 1)
        else:
            mapping[key] = _unscalar(rest, index)
            index += 1
    if not mapping:
        raise OssieError([f"YAML line {index + 1} has an empty map"])
    return mapping, index


def _parse_list(lines, index, level):
    items = []
    while index < len(lines):
        indent = _indent(lines[index])
        if indent < level:
            break
        body = lines[index].lstrip()
        if indent != level or not body.startswith("- "):
            raise OssieError([f"YAML line {index + 1} is not a list item"])
        body = body[2:]
        if body.startswith('"'):
            items.append(_unscalar(body, index))
            index += 1
            continue
        key, rest = _split_key(body, index)
        item = {}
        if rest == "":
            raise OssieError([f"YAML line {index + 1} nests under the first list key"])
        item[key] = _unscalar(rest, index)
        index += 1
        if index < len(lines) and _indent(lines[index]) > level:
            more, index = _parse_map(lines, index, level + 1)
            overlap = set(item) & set(more)
            if overlap:
                raise OssieError([f"YAML repeats {sorted(overlap)[0]}"])
            item.update(more)
        items.append(item)
    if not items:
        raise OssieError(["YAML list is empty"])
    return items, index


def _indent(line):
    if not line or line.strip() == "":
        raise OssieError(["YAML has a blank line"])
    spaces = len(line) - len(line.lstrip(" "))
    if line[:spaces] != " " * spaces or spaces % 2:
        raise OssieError([f"YAML indent is not even spaces: {line!r}"])
    return spaces // 2


def _split_key(text, index):
    key, sep, rest = text.partition(":")
    if not sep or not _KEY.match(key) or (rest and not rest.startswith(" ")):
        raise OssieError([f"YAML line {index + 1} has no key"])
    return key, rest.strip()


def _unscalar(text, index):
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise OssieError([f"YAML line {index + 1} is not a quoted string"]) from exc
    if not isinstance(value, str):
        raise OssieError([f"YAML line {index + 1} is not a string"])
    return value
