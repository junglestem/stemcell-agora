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

OSSIE_VERSION = "0.3.0.dev0"
DATATYPE = {"string": "String", "integer": "Integer", "decimal": "Decimal", "boolean": "Boolean", "date": "Date"}
GAP_STATUSES = ("later", "no_public_docs", "auth_walled", "docs_too_thin")
INTEGRATIONS = Path(__file__).resolve().parent / "integrations"
COVERAGE = INTEGRATIONS / "coverage.toml"
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IRI = re.compile(r"^https://\S+$")
_MARKERS = (
    ("Preferred label:", "preferred"),
    ("Synonyms:", "synonyms"),
    ("Broader:", "broader"),
    ("Narrower:", "narrower"),
    ("Alignment:", "alignment"),
)


class OssieError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


@dataclass(frozen=True)
class Gap:
    integration: str
    status: str
    reason: str


@dataclass(frozen=True)
class Term:
    description: str
    preferred: str
    synonyms: tuple[str, ...]
    broader: tuple[str, ...]
    narrower: tuple[str, ...]
    alignment: str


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


def pack_directories(root: Path | None = None) -> tuple[Path, ...]:
    """Every pack directory: a folder whose ``wiki/index.md`` exists, at the root or under a department."""
    root = root or INTEGRATIONS
    if not root.is_dir():
        return ()
    found = []
    for path in sorted(root.rglob("index.md")):
        if path.parent.name != "wiki":
            continue
        pack = path.parent.parent
        if pack == root:
            continue
        found.append(pack)
    return tuple(found)


def prepared_packs(root: Path | None = None) -> tuple[str, ...]:
    names = [path.name for path in pack_directories(root)]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise OssieError([f"{name}: more than one pack directory" for name in repeated])
    return tuple(sorted(names))


def locate_pack(integration: str, root: Path | None = None) -> Path:
    """The one pack directory for an integration key. A missing pack returns the flat path emit already rejects."""
    root = root or INTEGRATIONS
    matches = [path for path in pack_directories(root) if path.name == integration]
    if len(matches) > 1:
        raise OssieError([f"{integration}: more than one pack directory"])
    if len(matches) == 1:
        return matches[0]
    return root / integration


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
        prepared = set(prepared_packs())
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
    root = Path(pack_dir) if pack_dir is not None else locate_pack(integration)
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


def _parse_index(text, integration):
    lines = _lines(text, f"{integration} index.md")
    if not lines[0].startswith("# ") or lines[0].startswith("## "):
        raise OssieError([f"{integration} index.md: the first line must be a heading"])
    if not lines[0][2:].strip():
        raise OssieError([f"{integration} index.md: the heading is empty"])
    intro, notes = [], []
    started = False
    for line in lines[1:]:
        if not started and line.startswith("## "):
            started = True
        (notes if started else intro).append(line)
    return _term(intro, f"{integration} index.md", integration), "\n".join(notes).strip()


def _parse_dataset(text, entity, catalog_fields):
    where = f"{entity}.md"
    lines = _lines(text, where)
    if lines[0] != f"# {entity}":
        raise OssieError([f"{where}: the heading must be '# {entity}'"])
    section = "intro"
    field = None
    buckets = {"intro": [], "notes": []}
    field_lines = {}
    problems = []
    for line in lines[1:]:
        if line == "## Fields":
            if section != "intro":
                problems.append(f"{where}: ## Fields must follow the introduction")
            section = "fields"
            field = None
            continue
        if line == "## Notes":
            if section != "fields":
                problems.append(f"{where}: ## Notes must follow the fields")
            section = "notes"
            continue
        if line.startswith("## "):
            problems.append(f"{where}: unexpected heading {line!r}")
            continue
        if line.startswith("### "):
            if section != "fields":
                problems.append(f"{where}: field {line[4:].strip()!r} is outside ## Fields")
                continue
            field = line[4:].strip()
            if not _NAME.match(field):
                problems.append(f"{where}: field name {field!r} is not a catalog name")
                field = None
                continue
            if field in field_lines:
                problems.append(f"{where}: field {field} is repeated")
            field_lines[field] = []
            continue
        if section == "intro":
            buckets["intro"].append(line)
        elif section == "notes":
            buckets["notes"].append(line)
        elif field is None:
            if line.strip():
                problems.append(f"{where}: text before the first field")
        else:
            field_lines[field].append(line)
    if problems:
        raise OssieError(problems)
    missing = [name for name in catalog_fields if name not in field_lines]
    unknown = [name for name in field_lines if name not in catalog_fields]
    problems = [f"{where}: field {name} is missing" for name in missing]
    problems += [f"{where}: field {name} is not in the read catalog" for name in unknown]
    if problems:
        raise OssieError(problems)
    term = _term(buckets["intro"], where, entity)
    parsed = {name: _term(field_lines[name], f"{where} field {name}", name) for name in catalog_fields}
    return term, parsed, "\n".join(buckets["notes"]).strip()


def _lines(text, where):
    if not isinstance(text, str) or not text.strip():
        raise OssieError([f"{where}: empty"])
    lines = text.splitlines()
    if not lines:
        raise OssieError([f"{where}: empty"])
    return lines


def _term(lines, where, identifier):
    found = {}
    prose = []
    problems = []
    for block in _blocks(lines):
        marker = next((item for item in _MARKERS if block.startswith(item[0])), None)
        if marker is None:
            prose.append(block)
            continue
        prefix, kind = marker
        if kind in found:
            problems.append(f"{where}: repeated {prefix[:-1]} line")
            continue
        found[kind] = (prefix, block)
    if "preferred" not in found:
        problems.append(f"{where}: needs one Preferred label line")
    if "synonyms" not in found:
        problems.append(f"{where}: needs one Synonyms line")
    if not prose:
        problems.append(f"{where}: description is empty")
    if problems:
        raise OssieError(problems)
    preferred = _single(found["preferred"][1], found["preferred"][0], where)
    synonyms = _several(found["synonyms"][1], found["synonyms"][0], where)
    broader = _several(found["broader"][1], found["broader"][0], where) if "broader" in found else ()
    narrower = _several(found["narrower"][1], found["narrower"][0], where) if "narrower" in found else ()
    alignment = _alignment(found["alignment"][1], where) if "alignment" in found else ""
    _distinct(where, identifier, preferred, synonyms, broader, narrower)
    return Term("\n\n".join(prose), preferred, synonyms, broader, narrower, alignment)


def _blocks(lines):
    """Prose wraps into paragraphs. A label line stays its own paragraph, even with no blank line around it."""
    blocks, current = [], []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if current:
                blocks.append(" ".join(current))
                current = []
            continue
        if any(stripped.startswith(prefix) for prefix, _kind in _MARKERS):
            if current:
                blocks.append(" ".join(current))
                current = []
            blocks.append(stripped)
            continue
        current.append(stripped)
    if current:
        blocks.append(" ".join(current))
    return blocks


def _single(line, prefix, where):
    raw = line.removeprefix(prefix).strip()
    label = prefix[:-1]
    if not raw:
        raise OssieError([f"{where}: {label} is empty"])
    if "," in raw:
        raise OssieError([f"{where}: {label} must be one label"])
    return raw


def _several(line, prefix, where):
    raw = line.removeprefix(prefix).strip()
    label = prefix[:-1].lower()
    if not raw:
        raise OssieError([f"{where}: {label} is empty"])
    parts = [part.strip() for part in raw.split(",")]
    problems = []
    if any(not part for part in parts):
        problems.append(f"{where}: a {label} is empty")
    seen = set()
    for part in parts:
        if part.casefold() in seen:
            problems.append(f"{where}: {label} {part!r} is repeated")
        seen.add(part.casefold())
    if problems:
        raise OssieError(problems)
    return tuple(parts)


def _alignment(line, where):
    raw = line.removeprefix("Alignment:").strip()
    if not _IRI.match(raw):
        raise OssieError([f"{where}: Alignment must be one https URL"])
    return raw


def _distinct(where, identifier, preferred, synonyms, broader, narrower):
    problems = []
    used = {identifier.casefold(), preferred.casefold()}
    for part in synonyms:
        folded = part.casefold()
        if folded == identifier.casefold():
            problems.append(f"{where}: synonym {part!r} repeats the name")
        elif folded == preferred.casefold():
            problems.append(f"{where}: synonym {part!r} repeats the preferred label")
        used.add(folded)
    for kind, parts in (("broader", broader), ("narrower", narrower)):
        for part in parts:
            folded = part.casefold()
            if folded in used:
                problems.append(f"{where}: {kind} {part!r} repeats another label")
            used.add(folded)
    if problems:
        raise OssieError(problems)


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
