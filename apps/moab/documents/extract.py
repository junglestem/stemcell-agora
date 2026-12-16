"""Extraction (#321): an uploaded file's bytes -> staged tables. Pure: bytes in, `Staged` out; no database, no network, nothing written back to the file (an upload is parsed, never modified).

Three families (`kinds.py`):
  table     a spreadsheet sheet, a CSV, a JSON record list: one `Table` per sheet or list, its first row the column names
  text      a PDF, Word, PowerPoint, Markdown, plain or rich text file: one `passage` table (position, section, text), a paragraph at a time
  database  a SQLite file, read table by table. Opened READ-ONLY: deserialized into memory (the stored bytes are never opened as a file), `query_only`, and an authorizer that allows nothing
            but reading; a progress handler bounds the time. The database's own triggers, views and pragmas are never run.

A file that cannot be read (wrong content for its extension, encrypted, corrupt, nothing in it) is a `Rejected` with words for the person. Whatever staging cuts to stay within its bounds (rows, columns,
tables, passages) is said in `notes`, so the person is told and the model's schema says so too; nothing is silently dropped.

Parsers read untrusted bytes, so the OOXML ones refuse a DTD outright (a Word or PowerPoint file never has one) and cap what a zip may expand to."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import struct
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

from .kinds import Kind

MAX_ROWS = 50_000  # staged rows per table
MAX_COLUMNS = 60  # staged columns per table
MAX_TABLES = 25  # staged tables per document (sheets, database tables)
MAX_PASSAGES = 5_000
MAX_PASSAGE_CHARS = 4_000
MAX_CELL_CHARS = 2_000
MAX_PDF_PAGES = 400
MAX_UNZIPPED = 200 * 1024 * 1024  # what an OOXML zip may expand to: a bound on a zip bomb
SQLITE_SECONDS = 8  # how long reading a database may take

PASSAGE = "passage"
PASSAGE_COLUMNS = [
    {"name": "position", "type": "integer", "label": "Order of this passage in the file, from the start"},
    {"name": "section", "type": "string", "label": "The page, slide or heading the passage sits under, when the file has them"},
    {"name": "text", "type": "string", "label": "The passage's text: one paragraph, or a part of a long one"},
]

_DIGIT_WORDS = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine"}


class Rejected(Exception):
    """The file cannot be staged; `message` says why in words a person can act on."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class Table:
    name: str  # schema entity name: lowercase letters and underscores
    label: str  # the sheet, table or section as the file calls it
    columns: list[dict]  # [{name, type, label}]
    rows: list[dict]
    truncated: bool = False


@dataclass
class Staged:
    tables: list[Table] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# --- names --------------------------------------------------------------------------------------------------------------------------------------------

def identifier(text: str, taken: set[str], fallback: str) -> str:
    """A schema name for a header or sheet title: lowercase letters and underscores only, at most 40 (names travel inside Lang, which carries no digits, so a digit is spelled: `q1` is `q_one`).
    Never one already in `taken`: a repeat gets a letter suffix. The original wording is kept as the field's description, so nothing is lost."""
    out = []
    for ch in str(text).strip().lower():
        if ch.isascii() and ch.isalpha():
            out.append(ch)
        elif ch in _DIGIT_WORDS:
            out.append("_" + _DIGIT_WORDS[ch] + "_")
        else:
            out.append("_")
    name = re.sub(r"_+", "_", "".join(out)).strip("_")[:40].strip("_") or fallback
    candidate, suffix = name, 0
    while candidate in taken:
        suffix += 1
        tail = "_" + "".join(chr(ord("a") + int(d)) for d in str(suffix))  # _b, _c ... : letters only
        candidate = name[: 40 - len(tail)] + tail
    taken.add(candidate)
    return candidate


# --- typing -------------------------------------------------------------------------------------------------------------------------------------------

_INT = re.compile(r"^-?(0|[1-9]\d{0,14})$")
_DEC = re.compile(r"^-?(0|[1-9]\d{0,14})\.\d{1,12}$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _clean(value):
    """One cell as the staged value, before typing: None for blank, text trimmed and bounded, dates ISO."""
    if value is None:
        return None
    if isinstance(value, bytes):
        return f"[binary, {len(value)} bytes]"
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        value = value.strip()
        return value[:MAX_CELL_CHARS] if value else None
    return value


def _kind_of(value) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "integer" if value.is_integer() and abs(value) < 1e15 else "decimal"
    if isinstance(value, Decimal):
        return "integer" if value == value.to_integral_value() else "decimal"
    if isinstance(value, str):
        if _INT.match(value):
            return "integer"
        if _DEC.match(value):
            return "decimal"
        if _ISO.match(value):
            try:
                date.fromisoformat(value)
                return "date"
            except ValueError:
                return "string"
        if value.lower() in ("true", "false"):
            return "boolean"
    return "string"


def infer(values: list) -> str:
    """The schema type of a column: the one type every present value agrees on, else string. integer and decimal together are decimal. A column with nothing in it is string."""
    kinds = {_kind_of(v) for v in values if v is not None}
    if not kinds:
        return "string"
    if kinds <= {"integer", "decimal"}:
        return "decimal" if "decimal" in kinds else "integer"
    return kinds.pop() if len(kinds) == 1 else "string"


def _typed(value, kind: str):
    if value is None:
        return None
    if kind == "integer":
        return int(Decimal(str(value))) if not isinstance(value, bool) else int(value)
    if kind == "decimal":
        try:
            return format(Decimal(str(value)).normalize(), "f")
        except InvalidOperation:
            return str(value)
    if kind == "boolean":
        return value if isinstance(value, bool) else str(value).lower() == "true"
    return str(value) if not isinstance(value, str) else value


def table_from_grid(label: str, grid: list[list], taken_tables: set[str], notes: list[str], *, headers: list[str] | None = None) -> Table | None:
    """A grid of cells (the first row the headers unless `headers` is given) as a typed Table; None when it holds nothing."""
    grid = [row for row in grid if any(c is not None for c in row)]
    if headers is None:
        if not grid:
            return None
        headers, grid = [("" if c is None else str(c)) for c in grid[0]], grid[1:]
    width = min(len(headers), MAX_COLUMNS)
    if len(headers) > MAX_COLUMNS:
        notes.append(f"'{label}' has {len(headers)} columns; the first {MAX_COLUMNS} are staged.")
    truncated = len(grid) > MAX_ROWS
    if truncated:
        notes.append(f"'{label}' has {len(grid):,} rows; the first {MAX_ROWS:,} are staged.")
        grid = grid[:MAX_ROWS]
    if width == 0:
        return None
    taken: set[str] = set()
    names = [identifier(h, taken, "column") if h.strip() else identifier(f"column {i + 1}", taken, "column") for i, h in enumerate(headers[:width])]
    columns, rows = [], [dict() for _ in grid]
    for at, name in enumerate(names):
        raw = [_clean(row[at]) if at < len(row) else None for row in grid]
        kind = infer(raw)
        columns.append({"name": name, "type": kind, "label": (headers[at].strip() or f"Column {at + 1}")[:200]})
        for row, value in zip(rows, raw):
            row[name] = _typed(value, kind)
    return Table(identifier(label, taken_tables, "table"), label[:200], columns, rows, truncated)


# --- bytes to text --------------------------------------------------------------------------------------------------------------------------------

def decode(data: bytes, what: str) -> str:
    if b"\x00" in data[:8192] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise Rejected(f"That does not look like a {what} file: it holds binary data, not text.")
    for encoding in ("utf-8-sig", "utf-16"):
        if encoding == "utf-16" and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            continue
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("cp1252", errors="replace")


def passages_from(blocks: list[tuple[str, str]], notes: list[str], what: str) -> Staged:
    """Staged passages from (section, text) blocks: each block split into passages of at most MAX_PASSAGE_CHARS, in order."""
    rows = []
    for section, text in blocks:
        text = re.sub(r"[ \t]+", " ", text).strip()
        while text:
            piece = text
            if len(piece) > MAX_PASSAGE_CHARS:
                cut = max(piece.rfind(". ", 0, MAX_PASSAGE_CHARS), piece.rfind(" ", 0, MAX_PASSAGE_CHARS))
                piece = text[: cut + 1 if cut > MAX_PASSAGE_CHARS // 2 else MAX_PASSAGE_CHARS]
            rows.append({"position": len(rows) + 1, "section": section[:200], "text": piece.strip()})
            text = text[len(piece):].strip()
    if not rows:
        raise Rejected(f"No text could be read from that {what}. (A scanned document is a picture of text, with no text in it to read.)")
    if len(rows) > MAX_PASSAGES:
        notes.append(f"The file has {len(rows):,} passages; the first {MAX_PASSAGES:,} are staged.")
    kept = rows[:MAX_PASSAGES]
    table = Table(PASSAGE, "Passages", [dict(c) for c in PASSAGE_COLUMNS], kept, len(rows) > MAX_PASSAGES)
    return Staged([table], notes)


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n|\r\n\s*\r\n", text.replace("\r\n", "\n").replace("\r", "\n")) if p.strip()]


# --- the families ---------------------------------------------------------------------------------------------------------------------------------

def _csv(data: bytes, notes: list[str]) -> Staged:
    text = decode(data, "CSV")
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    try:
        grid = [row for row in csv.reader(io.StringIO(text, newline=""), dialect)]
    except csv.Error as exc:
        raise Rejected(f"That CSV could not be read ({exc}).") from None
    table = table_from_grid("Data", [[c if c != "" else None for c in row] for row in grid], set(), notes)
    if table is None:
        raise Rejected("That CSV has no rows to read.")
    return Staged([table], notes)


def _check_zip(data: bytes) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise Rejected("That file is not a valid Office document (it is not a readable zip package).") from None
    if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED:
        raise Rejected("That file expands to far more than its size suggests, so it was not opened.")
    return archive


def _xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element:
    try:
        raw = archive.read(name)
    except KeyError:
        raise Rejected("That file is not the kind of document its name says.") from None
    if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw.upper():
        raise Rejected("That file carries a document type declaration, which a real Office document never does, so it was not opened.")
    try:
        return ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        raise Rejected("That file's content is damaged and could not be read.") from None


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _docx(data: bytes, notes: list[str]) -> Staged:
    root = _xml(_check_zip(data), "word/document.xml")
    blocks, heading = [], ""
    for p in root.iter(_W + "p"):
        style = p.find(f"{_W}pPr/{_W}pStyle")
        text = "".join(t.text or "" if t.tag == _W + "t" else "\t" if t.tag == _W + "tab" else "\n" if t.tag == _W + "br" else "" for t in p.iter() if t.tag in (_W + "t", _W + "tab", _W + "br")).strip()
        if not text:
            continue
        name = (style.get(_W + "val") if style is not None else "") or ""
        outline = p.find(f"{_W}pPr/{_W}outlineLvl")  # a heading by outline level, whatever its style is called
        if name.lower().startswith(("heading", "title")) or (outline is not None and (outline.get(_W + "val") or "9").isdigit() and int(outline.get(_W + "val") or 9) < 9):
            heading = text[:200]
        blocks.append((heading, text))
    return passages_from(blocks, notes, "Word document")


def _pptx(data: bytes, notes: list[str]) -> Staged:
    archive = _check_zip(data)
    slides = sorted((n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
    if not slides:
        raise Rejected("That file is not the kind of document its name says.")
    blocks = []
    for number, name in enumerate(slides, 1):
        root = _xml(archive, name)
        for paragraph in root.iter(_A + "p"):
            text = "".join(t.text or "" for t in paragraph.iter(_A + "t")).strip()
            if text:
                blocks.append((f"Slide {number}", text))
    return passages_from(blocks, notes, "PowerPoint deck")


def _doc(data: bytes, notes: list[str]) -> Staged:
    """A legacy Word (97-2003) file: the main document's text, read from the file's piece table. Formatting, images, headers and footnotes are not read."""
    import olefile

    if not data.startswith(b"\xd0\xcf\x11\xe0"):
        raise Rejected("That file is not a Word document.")
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
        word = ole.openstream("WordDocument").read()
        if struct.unpack_from("<H", word, 0)[0] != 0xA5EC:
            raise Rejected("That file is not a Word document.")
        flags = struct.unpack_from("<H", word, 0x0A)[0]
        if flags & 0x0100:
            raise Rejected("That Word document is encrypted, so it cannot be read.")
        table = ole.openstream("1Table" if flags & 0x0200 else "0Table").read()
        csw = struct.unpack_from("<H", word, 32)[0]
        lw = 32 + 2 + csw * 2  # FibRgLw97 starts after the count that follows FibRgW97
        cslw = struct.unpack_from("<H", word, lw)[0]
        ccp_text = struct.unpack_from("<i", word, lw + 2 + 12)[0]  # characters in the main document
        pairs = lw + 2 + cslw * 4 + 2
        fc_clx, lcb_clx = struct.unpack_from("<II", word, pairs + 33 * 8)
        clx = table[fc_clx: fc_clx + lcb_clx]
        at = 0
        while clx[at] == 1:  # skip the property modifiers
            at += 3 + struct.unpack_from("<H", clx, at + 1)[0]
        if clx[at] != 2:
            raise Rejected("That Word document's text could not be located.")
        size = struct.unpack_from("<I", clx, at + 1)[0]
        plc = clx[at + 5: at + 5 + size]
        count = (size - 4) // 12
        cps = struct.unpack_from(f"<{count + 1}I", plc, 0)
        text = []
        for i in range(count):
            fc = struct.unpack_from("<I", plc, 4 * (count + 1) + 8 * i + 2)[0]
            length = cps[i + 1] - cps[i]
            if fc & 0x40000000:
                start = (fc & 0x3FFFFFFF) // 2
                text.append(word[start: start + length].decode("cp1252", errors="replace"))
            else:
                start = fc & 0x3FFFFFFF
                text.append(word[start: start + length * 2].decode("utf-16-le", errors="replace"))
        full = "".join(text)[: ccp_text if ccp_text > 0 else None]
    except Rejected:
        raise
    except (OSError, KeyError, struct.error, IndexError, ValueError):
        raise Rejected("That Word document could not be read: it is damaged or in a variant this reader does not handle.") from None
    full = re.sub(r"\x13[^\x14\x15]*\x14", "", full)  # a field's instruction; its result is kept
    full = full.replace("\x07", "\t").replace("\x0b", "\n").replace("\x0c", "\n\n").replace("\r", "\n\n")
    full = re.sub(r"[\x00-\x08\x0e-\x1f]", "", full)
    return passages_from([("", p) for p in paragraphs(full)], notes, "Word document")


def _rtf(data: bytes, notes: list[str]) -> Staged:
    from striprtf.striprtf import rtf_to_text

    if not data.lstrip().startswith(b"{\\rtf"):
        raise Rejected("That file is not a rich text (.rtf) document.")
    try:
        text = rtf_to_text(data.decode("latin-1"), errors="ignore")
    except Exception:  # the converter is third-party and its failures are many; none is worth more than "could not read"
        raise Rejected("That rich text file could not be read.") from None
    return passages_from([("", p.strip()) for p in text.replace("\r", "\n").split("\n") if p.strip()], notes, "rich text file")  # RTF marks a paragraph with \par, which the converter writes as one line break


def _pdf(data: bytes, notes: list[str]) -> Staged:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    if not data.lstrip().startswith(b"%PDF"):
        raise Rejected("That file is not a PDF.")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise Rejected("That PDF is password-protected, so it cannot be read. Upload an unprotected copy.")
        pages = list(reader.pages)
        if len(pages) > MAX_PDF_PAGES:
            notes.append(f"The PDF has {len(pages)} pages; the first {MAX_PDF_PAGES} are staged.")
        blocks = []
        for number, page in enumerate(pages[:MAX_PDF_PAGES], 1):
            for part in paragraphs(page.extract_text() or ""):
                blocks.append((f"Page {number}", part))
    except Rejected:
        raise
    except (PyPdfError, ValueError, KeyError, OSError, RecursionError, TypeError, AttributeError):
        raise Rejected("That PDF could not be read: it is damaged or in a form this reader does not handle.") from None
    return passages_from(blocks, notes, "PDF")


def _markdown(data: bytes, notes: list[str]) -> Staged:
    heading, blocks = "", []
    for part in paragraphs(decode(data, "Markdown")):
        first = part.splitlines()[0]
        if re.match(r"#{1,6}\s+\S", first):
            heading = re.sub(r"^#+\s*", "", first).strip()[:200]
        blocks.append((heading, part))
    return passages_from(blocks, notes, "Markdown file")


def _text(data: bytes, notes: list[str]) -> Staged:
    return passages_from([("", p) for p in paragraphs(decode(data, "text"))], notes, "text file")


def _xlsx(data: bytes, notes: list[str]) -> Staged:
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    _check_zip(data)
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError, OSError):
        raise Rejected("That is not a readable Excel (.xlsx) workbook.") from None
    staged, taken = Staged(notes=notes), set()
    try:
        for sheet in book.worksheets:
            if len(staged.tables) >= MAX_TABLES:
                notes.append(f"The workbook has more than {MAX_TABLES} sheets; the first {MAX_TABLES} are staged.")
                break
            grid = []
            for row in sheet.iter_rows(values_only=True):
                grid.append(list(row))
                if len(grid) > MAX_ROWS + 2:
                    break
            table = table_from_grid(sheet.title, grid, taken, notes)
            if table is not None:
                staged.tables.append(table)
    finally:
        book.close()
    if not staged.tables:
        raise Rejected("That workbook has no data in it.")
    return staged


def _xls(data: bytes, notes: list[str]) -> Staged:
    import xlrd

    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except (xlrd.XLRDError, struct.error, ValueError, OSError, IndexError, KeyError, AssertionError):
        raise Rejected("That is not a readable Excel (.xls) workbook.") from None
    staged, taken = Staged(notes=notes), set()
    try:
        for index in range(book.nsheets):
            if len(staged.tables) >= MAX_TABLES:
                notes.append(f"The workbook has more than {MAX_TABLES} sheets; the first {MAX_TABLES} are staged.")
                break
            sheet = book.sheet_by_index(index)
            grid = []
            for r in range(min(sheet.nrows, MAX_ROWS + 2)):
                row = []
                for cell in sheet.row(r):
                    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                        row.append(None)
                    elif cell.ctype == xlrd.XL_CELL_DATE:
                        try:
                            row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                        except (xlrd.xldate.XLDateError, OverflowError, ValueError):
                            row.append(None)
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        row.append(bool(cell.value))
                    else:
                        row.append(cell.value)
                grid.append(row)
            table = table_from_grid(sheet.name, grid, taken, notes)
            if table is not None:
                staged.tables.append(table)
            book.unload_sheet(index)
    finally:
        book.release_resources()
    if not staged.tables:
        raise Rejected("That workbook has no data in it.")
    return staged


def _flat(value, prefix: str, out: list[list], depth: int = 0) -> None:
    if isinstance(value, dict) and depth < 4:
        for key, inner in value.items():
            _flat(inner, f"{prefix}.{key}" if prefix else str(key), out, depth + 1)
    elif isinstance(value, list) and depth < 4 and value and not all(isinstance(v, (dict, list)) for v in value):
        out.append([prefix, json.dumps(value, ensure_ascii=False)[:MAX_CELL_CHARS]])
    else:
        out.append([prefix, value if not isinstance(value, (dict, list)) else json.dumps(value, ensure_ascii=False)[:MAX_CELL_CHARS]])


def _records(label: str, items: list, taken: set[str], notes: list[str]) -> Table | None:
    keys: list[str] = []
    for item in items[:MAX_ROWS]:
        for key in item:
            if key not in keys and len(keys) < MAX_COLUMNS * 4:
                keys.append(key)
    grid = [[(json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for v in (item.get(k) for k in keys)] for item in items]
    return table_from_grid(label, grid, taken, notes, headers=[str(k) for k in keys])


def _json(data: bytes, notes: list[str]) -> Staged:
    try:
        value = json.loads(decode(data, "JSON"), parse_float=Decimal)
    except (ValueError, RecursionError):
        raise Rejected("That file is not valid JSON.") from None
    staged, taken = Staged(notes=notes), set()
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        table = _records("Records", value, taken, notes)
        if table is not None:
            staged.tables.append(table)
    elif isinstance(value, dict):
        rest = {}
        for key, inner in value.items():
            if isinstance(inner, list) and inner and all(isinstance(v, dict) for v in inner) and len(staged.tables) < MAX_TABLES:
                table = _records(str(key), inner, taken, notes)
                if table is not None:
                    staged.tables.append(table)
            else:
                rest[key] = inner
        if rest:
            flat: list[list] = []
            _flat(rest, "", flat)
            table = table_from_grid("Properties", flat[:MAX_ROWS], taken, notes, headers=["path", "value"])
            if table is not None:
                staged.tables.append(table)
    elif isinstance(value, list) and value:
        table = table_from_grid("Values", [[v if not isinstance(v, (dict, list)) else json.dumps(v)] for v in value], taken, notes, headers=["value"])
        if table is not None:
            staged.tables.append(table)
    if not staged.tables:
        raise Rejected("That JSON holds no records or values to read.")
    return staged


def _read_only_connection(data: bytes, started: float | None = None) -> sqlite3.Connection:
    """The upload as an in-memory SQLite connection that can only read: deserialized (the stored bytes are never opened as a file or written back), `query_only`, a time bound, and an authorizer
    that refuses every action but SELECT / READ / FUNCTION (no pragma, attach, write or schema change), so a hostile database can do no more than be read. Its triggers and views never run."""
    started = time.monotonic() if started is None else started
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(data)
        conn.execute("PRAGMA query_only = ON")
        conn.set_progress_handler(lambda: 1 if time.monotonic() - started > SQLITE_SECONDS else 0, 10_000)
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # a damaged file fails here, while the connection is still ours to close
        allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
        conn.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY)
    except BaseException:
        conn.close()
        raise
    return conn


def _sqlite(data: bytes, notes: list[str]) -> Staged:
    if not data.startswith(b"SQLite format 3\x00"):
        raise Rejected("That file is not a SQLite database.")
    started = time.monotonic()
    conn = None
    try:
        conn = _read_only_connection(data, started)
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        staged, taken = Staged(notes=notes), set()
        for name in names:
            if len(staged.tables) >= MAX_TABLES:
                notes.append(f"The database has more than {MAX_TABLES} tables; the first {MAX_TABLES} are staged.")
                break
            quoted = '"' + name.replace('"', '""') + '"'
            cursor = conn.execute(f"SELECT * FROM {quoted} LIMIT {MAX_ROWS + 1}")  # noqa: S608 (name comes from sqlite_master and is quoted)
            headers = [d[0] for d in cursor.description or []]
            grid = [list(row) for row in cursor.fetchall()]
            table = table_from_grid(name, grid, taken, notes, headers=headers)
            if table is not None:
                if len(grid) > MAX_ROWS:
                    table.truncated = True
                staged.tables.append(table)
    except sqlite3.Error as exc:
        if time.monotonic() - started > SQLITE_SECONDS:
            raise Rejected("That database took too long to read, so it was not staged.") from None
        raise Rejected(f"That SQLite database could not be read ({exc}).") from None
    finally:
        if conn is not None:
            conn.close()
    if not staged.tables:
        raise Rejected("That database has no tables with data in it.")
    return staged


_READERS = {".csv": _csv, ".xlsx": _xlsx, ".xls": _xls, ".docx": _docx, ".doc": _doc, ".txt": _text, ".pptx": _pptx, ".md": _markdown, ".json": _json, ".rtf": _rtf, ".pdf": _pdf, ".sqlite": _sqlite, ".db": _sqlite}


def extract(kind: Kind, data: bytes) -> Staged:
    """Stage one file. Raises `Rejected` (never anything else a person would see) when it cannot be."""
    try:
        staged = _READERS[kind.extension](data, [])
    except Rejected:
        raise
    except (MemoryError, RecursionError):
        raise Rejected("That file is too complex to read.") from None
    if not staged.tables:
        raise Rejected("Nothing could be read from that file.")
    return staged
