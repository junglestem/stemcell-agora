"""Location and parsing for the semantics wiki packs."""

import re
from dataclasses import dataclass
from pathlib import Path

INTEGRATIONS = Path(__file__).resolve().parent / "integrations"
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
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
class Term:
    description: str
    preferred: str
    synonyms: tuple[str, ...]
    broader: tuple[str, ...]
    narrower: tuple[str, ...]
    alignment: str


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


def parse_dataset(text, entity, catalog_fields):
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
