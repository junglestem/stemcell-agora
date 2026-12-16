"""The file types a person may upload (#321): the ONE list the upload check, the drawer's icons, the docs and the generated help guide all read, so they cannot disagree.

A kind is one file extension. Its `icon` is the label drawn on the portrait paper icon and its `hue` picks the icon's colour (the suite's categorical series colours, so the family reads as one
set in every theme and in light and dark). `family` is how its content is staged: `table` (rows and columns: spreadsheets, CSV, JSON records), `text` (passages: documents, slides, PDFs) or
`database` (a SQLite file, read table by table)."""
from __future__ import annotations

from dataclasses import dataclass

TABLE, TEXT, DATABASE = "table", "text", "database"


@dataclass(frozen=True)
class Kind:
    extension: str  # lower case, with the dot
    label: str  # what a person calls the type
    icon: str  # the letters on the paper icon
    family: str
    hue: int  # 0..7: the series colour (--s0..--s7) the icon takes


KINDS: tuple[Kind, ...] = (
    Kind(".pdf", "PDF", "PDF", TEXT, 0),
    Kind(".csv", "CSV", "CSV", TABLE, 2),
    Kind(".xlsx", "Excel", "XLSX", TABLE, 2),
    Kind(".xls", "Excel (older)", "XLS", TABLE, 2),
    Kind(".docx", "Word", "DOCX", TEXT, 4),
    Kind(".doc", "Word (older)", "DOC", TEXT, 4),
    Kind(".txt", "Text", "TXT", TEXT, 7),
    Kind(".pptx", "PowerPoint", "PPTX", TEXT, 1),
    Kind(".md", "Markdown", "MD", TEXT, 5),
    Kind(".json", "JSON", "JSON", TABLE, 3),
    Kind(".rtf", "Rich text", "RTF", TEXT, 6),
    Kind(".sqlite", "SQLite database", "DB", DATABASE, 7),
    Kind(".db", "SQLite database", "DB", DATABASE, 7),
)
BY_EXTENSION = {k.extension: k for k in KINDS}

# How each family is staged, in a person's words: the help guide prints these, so what it says is what `extract` does (see `apps/documents/extract.py`).
FAMILY_TITLES = {TABLE: "Spreadsheets and records", TEXT: "Documents, slides and text", DATABASE: "Databases"}
READING = {
    TABLE: "Staged as tables of typed columns: one table per Excel sheet, or one for the whole CSV or JSON file. The first row names the columns; numbers, dates and true/false are recognised.",
    TEXT: "Staged as passages of text, in reading order, each with the heading, slide or page it sits under. Pictures, charts and formatting are not read; a scanned PDF with no text layer cannot be.",
    DATABASE: "Read-only, table by table: each table becomes one staged table of typed columns. Nothing in the database is run or changed: its triggers, views and pragmas never execute, and the stored file is never opened as a database file.",
}

# Named in the refusal so a person is told why, not only "not accepted": Access has no reliable reader in the stack, and the older PowerPoint format has none either.
NOT_ACCEPTED = {
    ".accdb": "Access databases (.accdb, .mdb) are not accepted: there is no reliable way to read them here. Export the tables to CSV or Excel and upload those.",
    ".mdb": "Access databases (.accdb, .mdb) are not accepted: there is no reliable way to read them here. Export the tables to CSV or Excel and upload those.",
    ".ppt": "The older PowerPoint format (.ppt) is not accepted. Save the deck as .pptx and upload that.",
}


def extension_of(filename: str) -> str:
    dot = filename.rfind(".")
    return filename[dot:].lower() if dot > 0 else ""


def kind_for(filename: str) -> Kind | None:
    return BY_EXTENSION.get(extension_of(filename))


def accepted_list() -> str:
    """The accepted types as a sentence fragment: "PDF (.pdf), CSV (.csv), Excel (.xlsx, .xls) ..." grouped by label, in the order above."""
    groups: dict[str, list[str]] = {}
    for k in KINDS:
        groups.setdefault(k.label.split(" (")[0], []).append(k.extension)
    return ", ".join(f"{label} ({', '.join(exts)})" for label, exts in groups.items())


def accept_attribute() -> str:
    """The `accept` attribute of the file picker: every accepted extension."""
    return ",".join(k.extension for k in KINDS)
