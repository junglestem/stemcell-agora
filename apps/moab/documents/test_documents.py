"""Documents (#321): a person's uploaded files as data sources.

Held here: every accepted type is accepted and every other is refused with a reason (by extension AND by what is inside); the limits (10 MB a file, 100 MB a person); extraction stages each family the
way its kind says (spreadsheets and CSV and JSON to typed tables, documents and slides and PDFs to passages, SQLite table by table, read-only); one person's documents are never another's; deleting a
document removes the file and every staged row; and a document is an ordinary source to the integration seam (checked, read, mixed with an adapter's, labelled as an uploaded file).
Ported from the frozen Moab Documents service tests."""
import io
import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from apps.core.services import utcnow

from ..scope import Scope
from .. import integrations

from . import extract, kinds, services, sources
from .models import Document, DocumentTable

FIXTURES = Path(__file__).parent / "fixtures"
ALICE, BOB = "sub-alice", "sub-bob"
ALICE_SCOPE = Scope("owner", frozenset({"devops", "finance", "prism", "canopy"}), owner_sub=ALICE)
BOB_SCOPE = Scope("owner", frozenset({"devops", "finance", "prism", "canopy"}), owner_sub=BOB)
PUBLIC = Scope("anonymous", frozenset({"devops"}), public_only=True)

CSV = b"Region,Units,Revenue,Day,Active\nNorth,120,1500.50,2026-01-15,true\nSouth,80,900,2026-02-01,false\nEast,,0.25,,true\n"
MARKDOWN = b"# Plan\n\nWe will ship in spring.\n\n## Risks\n\nFrost is the main risk to the pear crop.\n"
TEXT = b"First paragraph about apples.\n\nSecond paragraph about pears and the supplier termination clause.\n"
JSON_RECORDS = json.dumps([{"name": "alpha", "open": 3, "tags": ["a", "b"]}, {"name": "beta", "open": 0, "meta": {"x": 1}}]).encode()


def sqlite_bytes(statements=("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer TEXT, total REAL, placed DATE)", "INSERT INTO orders VALUES (1, 'Ada', 10.5, '2026-03-01'), (2, 'Bo', 20, '2026-03-02')", "CREATE TABLE notes (body TEXT)", "INSERT INTO notes VALUES ('hello')", "CREATE TABLE blobs (data BLOB)", "INSERT INTO blobs VALUES (x'0001')")) -> bytes:
    conn = sqlite3.connect(":memory:")
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    data = conn.serialize()
    conn.close()
    return bytes(data)


def documents_in(catalog) -> list[str]:
    return [i.key for i in catalog if i.kind == integrations.DOCUMENT]


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class KindsTests(SimpleTestCase):
    def test_the_accepted_types_are_exactly_the_ones_the_issue_lists(self):
        self.assertEqual(sorted(k.extension for k in kinds.KINDS), sorted([".pdf", ".csv", ".xlsx", ".xls", ".docx", ".doc", ".txt", ".pptx", ".md", ".json", ".rtf", ".sqlite", ".db"]))

    def test_the_limits_are_ten_megabytes_a_file_and_a_hundred_a_person(self):
        self.assertEqual(services.MAX_FILE_BYTES, 10 * 1024 * 1024)
        self.assertEqual(services.MAX_USER_BYTES, 100 * 1024 * 1024)

    def test_every_type_has_a_paper_icon_label_in_one_family_of_colours(self):
        labels = {k.icon for k in kinds.KINDS}
        self.assertEqual(labels, {"PDF", "CSV", "XLSX", "XLS", "DOCX", "DOC", "TXT", "PPTX", "MD", "JSON", "RTF", "DB"})  # the icon set the issue names (XLS/XLSX, DOC/DOCX and DB are each a family)
        self.assertTrue(all(0 <= k.hue <= 7 for k in kinds.KINDS))

    def test_access_and_the_older_powerpoint_are_refused_by_name(self):
        for name in ("a.accdb", "a.mdb", "a.ppt"):
            self.assertIsNone(kinds.kind_for(name))
            self.assertIn(kinds.extension_of(name), kinds.NOT_ACCEPTED)

    def test_the_extension_is_read_case_insensitively_and_only_after_a_dot(self):
        self.assertEqual(kinds.kind_for("REPORT.PDF").extension, ".pdf")
        self.assertIsNone(kinds.kind_for("pdf"))
        self.assertIsNone(kinds.kind_for(".pdf"))


class IdentifierTests(SimpleTestCase):
    def test_a_header_becomes_letters_and_underscores_with_digits_spelled(self):
        self.assertEqual(extract.identifier("Q1 2024 Sales", set(), "c"), "q_one_two_zero_two_four_sales")
        self.assertEqual(extract.identifier("  Total ($) ", set(), "c"), "total")
        self.assertEqual(extract.identifier("", set(), "column"), "column")
        self.assertRegex(extract.identifier("x" * 90, set(), "c"), r"^[a-z_]{1,40}$")

    def test_a_repeat_gets_a_letter_suffix_never_a_digit(self):
        taken = set()
        names = [extract.identifier("Name", taken, "c") for _ in range(3)]
        self.assertEqual(names, ["name", "name_b", "name_c"])
        self.assertTrue(all(extract.identifier(n, set(), "c") == n for n in names))


class UploadAcceptanceTests(TestCase):
    """Each accepted type is accepted and staged; each refusal says why."""

    def upload(self, name, data, owner=ALICE):
        return services.upload(owner, name, data)

    def test_every_accepted_type_is_accepted(self):
        cases = {
            "report.pdf": fixture("report.pdf"), "data.csv": CSV, "sales.xlsx": fixture("sales.xlsx"), "sales.xls": fixture("sales.xls"), "report.docx": fixture("report.docx"),
            "report.doc": fixture("report.doc"), "notes.txt": TEXT, "deck.pptx": fixture("deck.pptx"), "plan.md": MARKDOWN, "records.json": JSON_RECORDS, "report.rtf": fixture("report.rtf"),
            "app.sqlite": sqlite_bytes(), "app.db": sqlite_bytes(),
        }
        self.assertEqual({kinds.extension_of(n) for n in cases}, {k.extension for k in kinds.KINDS}, "a case for every accepted extension")
        for name, data in cases.items():
            with self.subTest(name):
                document = self.upload(name, data)
                self.assertEqual(document.name, name)
                self.assertEqual(bytes(document.content), data, "the stored file is a copy of exactly what was sent")
                self.assertGreater(document.tables.count(), 0)

    def refused(self, name, data, status, *needles):
        with self.assertRaises(services.UploadError) as caught:
            self.upload(name, data)
        self.assertEqual(caught.exception.status, status, caught.exception.message)
        for needle in needles:
            self.assertIn(needle, caught.exception.message)
        self.assertEqual(Document.objects.count(), 0, "a refused upload leaves nothing behind")

    def test_the_wrong_type_is_refused_and_the_message_lists_what_is_accepted(self):
        self.refused("setup.exe", b"MZ\x00\x00", 415, ".exe is not accepted", "PDF (.pdf)", "SQLite database (.sqlite, .db)")
        self.refused("noextension", b"abc", 415, "not accepted")
        self.refused("archive.zip", b"PK\x03\x04", 415, ".zip")

    def test_access_files_are_refused_with_the_reason(self):
        for name in ("sales.accdb", "sales.mdb"):
            self.refused(name, b"\x00\x01\x00\x00Standard Jet DB", 415, "Access databases", "CSV or Excel")
        self.refused("deck.ppt", b"\xd0\xcf\x11\xe0", 415, ".pptx")

    def test_content_that_is_not_what_the_extension_says_is_refused(self):
        self.refused("fake.pdf", b"this is not a pdf at all", 422, "not a PDF")
        self.refused("fake.xlsx", b"this is not a workbook", 422, "Office document")
        self.refused("fake.docx", b"this is not a document", 422, "Office document")
        self.refused("fake.doc", b"this is not a document", 422, "Word")
        self.refused("fake.pptx", b"nope", 422, "Office document")
        self.refused("fake.sqlite", b"not a database", 422, "SQLite")
        self.refused("fake.rtf", b"plain text", 422, "rich text")
        self.refused("fake.json", b"{not json", 422, "not valid JSON")
        self.refused("fake.csv", b"\x00\x01\x02binary", 422, "binary")
        self.refused("fake.txt", b"\x00\x01\x02binary", 422, "binary")

    def test_an_empty_file_and_an_empty_name_are_refused(self):
        self.refused("empty.csv", b"", 400, "empty")
        with self.assertRaises(services.UploadError):
            self.upload("", b"x")

    def test_an_unreadable_but_wellformed_file_says_what_is_wrong(self):
        self.refused("blank.csv", b"\n\n\n", 422, "no rows")
        self.refused("blank.txt", b"   \n\n  ", 422, "No text")

    def test_a_name_with_a_path_is_kept_only_as_its_last_part(self):
        self.assertEqual(self.upload("C:\\Users\\me\\docs\\a.csv", CSV).name, "a.csv")
        self.assertEqual(self.upload("../../etc/b.csv", CSV).name, "b.csv")

    def test_signed_out_there_is_no_owner_and_nothing_is_stored(self):
        with self.assertRaises(services.UploadError) as caught:
            services.upload("", "a.csv", CSV)
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(Document.objects.count(), 0)


class LimitTests(TestCase):
    def test_a_file_over_ten_megabytes_is_refused_before_anything_is_read(self):
        big = b"a,b\n" + b"1,2\n" * (services.MAX_FILE_BYTES // 4 + 10)
        self.assertGreater(len(big), services.MAX_FILE_BYTES)
        with patch("apps.moab.documents.extract.extract", side_effect=AssertionError("must not be parsed")):
            with self.assertRaises(services.UploadError) as caught:
                services.upload(ALICE, "big.csv", big)
        self.assertEqual(caught.exception.status, 413)
        self.assertIn("limit is 10 MB a file", caught.exception.message)

    def test_a_file_of_exactly_the_limit_is_allowed(self):
        row = b"a,b\n"
        data = row + b"1,2\n" * ((services.MAX_FILE_BYTES - len(row)) // 4)
        data += b" " * (services.MAX_FILE_BYTES - len(data))
        self.assertEqual(len(data), services.MAX_FILE_BYTES)
        self.assertEqual(services.upload(ALICE, "edge.csv", data).size_bytes, services.MAX_FILE_BYTES)

    def test_a_person_may_hold_a_hundred_megabytes_in_all_and_no_more(self):
        with patch.object(services, "MAX_USER_BYTES", 5 * len(CSV)):  # the same rule at test size: the real constants are asserted above
            for n in range(5):
                services.upload(ALICE, f"f{n}.csv", CSV)
            with self.assertRaises(services.UploadError) as caught:
                services.upload(ALICE, "one-too-many.csv", CSV)
            self.assertEqual(caught.exception.status, 413)
            self.assertEqual("Your document storage is full. Delete documents to make room.", caught.exception.message)
            self.assertEqual(Document.objects.filter(owner_sub=ALICE).count(), 5)
            services.upload(BOB, "bob.csv", CSV)  # the cap is per person: Bob has all his room
            document = Document.objects.filter(owner_sub=ALICE).first()
            services.remove(ALICE, document.pk)
            services.upload(ALICE, "now-fits.csv", CSV)  # deleting gave the room back

    def test_usage_adds_up_a_persons_own_files(self):
        services.upload(ALICE, "a.csv", CSV)
        services.upload(ALICE, "b.csv", CSV)
        services.upload(BOB, "c.csv", CSV)
        usage = services.usage(ALICE)
        self.assertEqual(usage["used"], 2 * len(CSV))
        self.assertEqual((usage["limit_text"], usage["file_limit_text"]), ("100 MB", "10 MB"))
        self.assertEqual(services.usage(BOB)["used"], len(CSV))
        self.assertEqual((usage["free"], usage["free_text"]), (services.MAX_USER_BYTES - 2 * len(CSV), "100 MB"), "free space is the quota (the cap the upload enforces) less what is used")
        self.assertEqual(usage["free_percent"], 100.0)

    def test_free_space_is_measured_against_the_configured_quota_and_never_goes_below_zero(self):
        with patch.object(services, "MAX_USER_BYTES", 4 * len(CSV)):
            services.upload(ALICE, "a.csv", CSV)
            usage = services.usage(ALICE)
            self.assertEqual((usage["limit"], usage["free"], usage["free_percent"]), (4 * len(CSV), 3 * len(CSV), 75.0))
        with patch.object(services, "MAX_USER_BYTES", len(CSV) - 1):  # the cap lowered under what is already stored
            usage = services.usage(ALICE)
            self.assertEqual((usage["free"], usage["free_percent"]), (0, 0.0))
        self.assertEqual(services.usage("")["free_text"], "100 MB")

    def test_the_floppy_label_is_two_lines_first_name_possessive_over_docs_and_shrinks_then_cuts_a_long_name(self):
        """#395: line 1 is the FIRST name possessive, line 2 is "Docs", never a last name; one size, bigger than the old one-line label, shrinking as the first name grows so it always fits, and cut with an ellipsis past the smallest legible size."""
        short, medium, long_name = services.disk_label("Charlie Smith"), services.disk_label("Maximilian Bartholomew"), services.disk_label("Maximilianalexanderchristophersebastian Featherstonehaugh")
        self.assertEqual((short["first"], short["second"]), ("Charlie's", "Docs"))
        self.assertEqual(services.disk_label("Charlie")["first"], "Charlie's")
        self.assertNotIn("Smith", repr(short), "no last name, ever")
        self.assertNotIn("Featherstonehaugh", repr(long_name))
        self.assertLess(float(medium["size"]), float(short["size"]))
        self.assertEqual(float(services.disk_label("Al")["size"]), services.LABEL_MAX_SIZE, "a short name is full size")
        self.assertGreater(float(short["size"]), 10.0, "larger than the old one-line label's biggest size")
        self.assertTrue(long_name["first"].endswith("…'s"))
        for who in ("Al", "Charlie", "Christopher Alexander", "Maximilianalexanderchristophersebastian Featherstonehaugh"):
            label = services.disk_label(who)
            for line in (label["first"], label["second"]):
                self.assertLessEqual(len(line) * services.LABEL_EM * float(label["size"]), services.LABEL_WIDTH + 0.5, f"{who}: the line fits the label")
            self.assertGreaterEqual(float(label["size"]), services.LABEL_MIN_SIZE)
            self.assertLess(float(label["y1"]), float(label["y2"]))
        self.assertEqual(services.disk_label("")["first"], "My", "no name: still a sensible label")
        self.assertEqual(services.disk_label("")["second"], "Docs")
        self.assertEqual(services.disk_label("  A\tB \n")["first"], "A's", "whitespace and control characters are collapsed, the first word is the first name")
        self.assertEqual(services.disk_label("ada@example.com")["first"], "ada's", "an address is not a name: the part before the @")

    def test_size_text_scales_its_unit_and_usage_flags_under_ten_percent_free(self):
        """#384: the bar's readout is KB / MB / GB as the values grow, the fill is the used share, and `low` is free strictly under a tenth of the quota."""
        KB, MB, GB = 1024, 1024**2, 1024**3
        self.assertEqual([services.size_text(n) for n in (0, 1, 512 * KB, MB, 100 * MB, 1536 * KB, GB, 3 * GB // 2, 100 * GB)], ["0 KB", "1 KB", "512 KB", "1 MB", "100 MB", "1.5 MB", "1 GB", "1.5 GB", "100 GB"])
        with patch.object(services, "MAX_USER_BYTES", 10 * len(CSV)):
            self.assertEqual((services.usage("")["used_percent"], services.usage("")["low"]), (0.0, False))
            services.upload(ALICE, "a.csv", CSV)
            self.assertEqual((services.usage(ALICE)["used_percent"], services.usage(ALICE)["low"]), (10.0, False))
            for name in "bcdefghi":
                services.upload(ALICE, f"{name}.csv", CSV)
            usage = services.usage(ALICE)  # nine tenths used: exactly 10% free is not yet under it
            self.assertEqual((usage["used_percent"], usage["low"]), (90.0, False))
            services.upload(ALICE, "j.csv", CSV)
            usage = services.usage(ALICE)
            self.assertEqual((usage["used_percent"], usage["free"], usage["low"]), (100.0, 0, True))


class ExtractionTests(SimpleTestCase):
    """What each family stages."""

    def stage(self, name, data):
        return extract.extract(kinds.kind_for(name), data)

    def test_csv_stages_one_typed_table_from_its_header(self):
        [table] = self.stage("data.csv", CSV).tables
        self.assertEqual([(c["name"], c["type"]) for c in table.columns], [("region", "string"), ("units", "integer"), ("revenue", "decimal"), ("day", "date"), ("active", "boolean")])
        self.assertEqual(table.rows[0], {"region": "North", "units": 120, "revenue": "1500.5", "day": "2026-01-15", "active": True})
        self.assertEqual(table.rows[2]["units"], None, "a blank cell is missing, never zero")
        self.assertEqual(table.columns[0]["label"], "Region", "the file's own wording is kept as the description")

    def test_csv_delimiters_are_sniffed(self):
        [table] = self.stage("semi.csv", b"a;b\n1;2\n3;4\n").tables
        self.assertEqual([c["name"] for c in table.columns], ["a", "b"])
        self.assertEqual(len(table.rows), 2)

    def test_a_leading_zero_is_text_not_a_number(self):
        [table] = self.stage("ids.csv", b"zip\n01234\n00501\n").tables
        self.assertEqual(table.columns[0]["type"], "string")
        self.assertEqual(table.rows[0]["zip"], "01234")

    def test_excel_stages_one_table_per_sheet_with_digits_spelled_in_names(self):
        for name in ("sales.xlsx", "sales.xls"):
            with self.subTest(name):
                staged = self.stage(name, fixture(name))
                self.assertEqual([t.name for t in staged.tables], ["q_one_sales", "targets"])
                self.assertEqual(staged.tables[0].label, "Q1 Sales")
                self.assertEqual([(c["name"], c["type"]) for c in staged.tables[0].columns], [("region", "string"), ("units", "integer"), ("revenue", "decimal"), ("day", "date")])
                self.assertEqual(staged.tables[0].rows[0], {"region": "North", "units": 120, "revenue": "1500.5", "day": "2026-01-15"})

    def test_json_records_become_a_table_and_nested_values_are_kept_as_text(self):
        [table] = self.stage("r.json", JSON_RECORDS).tables
        self.assertEqual({c["name"] for c in table.columns}, {"name", "open", "tags", "meta"})
        self.assertEqual(table.rows[0]["tags"], '["a", "b"]')
        self.assertEqual(table.rows[1]["open"], 0)

    def test_json_object_stages_its_lists_of_records_and_its_other_properties(self):
        data = json.dumps({"title": "Stock", "owner": {"name": "Ada"}, "items": [{"sku": "a", "qty": 2}, {"sku": "b", "qty": 5}]}).encode()
        staged = self.stage("o.json", data)
        self.assertEqual([t.name for t in staged.tables], ["items", "properties"])
        self.assertEqual(staged.tables[1].rows, [{"path": "title", "value": "Stock"}, {"path": "owner.name", "value": "Ada"}])

    def test_text_documents_stage_passages_with_their_section(self):
        for name in ("report.docx", "report.doc"):
            with self.subTest(name):
                [table] = self.stage(name, fixture(name)).tables
                self.assertEqual(table.name, "passage")
                texts = [r["text"] for r in table.rows]
                self.assertEqual(texts[0], "Harvest report")
                self.assertIn("The orchard produced forty tonnes of apples in the autumn season.", texts)
                self.assertEqual([r["position"] for r in table.rows], list(range(1, len(texts) + 1)))
        [docx] = self.stage("report.docx", fixture("report.docx")).tables
        self.assertEqual({r["text"]: r["section"] for r in docx.rows}["Next season looks strong."], "Outlook", "a passage sits under the heading before it")

    def test_a_deck_stages_its_text_by_slide(self):
        [table] = self.stage("deck.pptx", fixture("deck.pptx")).tables
        self.assertEqual([(r["section"], r["text"]) for r in table.rows], [("Slide 1", "Quarterly review"), ("Slide 1", "Revenue grew in the north"), ("Slide 2", "Risks")])

    def test_a_pdf_stages_its_text_by_page(self):
        [table] = self.stage("report.pdf", fixture("report.pdf")).tables
        self.assertEqual({r["section"] for r in table.rows}, {"Page 1"})
        self.assertIn("termination clause", " ".join(r["text"] for r in table.rows))

    def test_rtf_markdown_and_text_stage_passages(self):
        [rtf] = self.stage("r.rtf", fixture("report.rtf")).tables
        self.assertIn("Harvest report", [r["text"] for r in rtf.rows])
        [md] = self.stage("p.md", MARKDOWN).tables
        self.assertEqual({r["text"]: r["section"] for r in md.rows}["Frost is the main risk to the pear crop."], "Risks")
        [txt] = self.stage("n.txt", TEXT).tables
        self.assertEqual(len(txt.rows), 2)

    def test_a_long_paragraph_is_split_and_each_piece_is_bounded(self):
        [table] = self.stage("long.txt", (b"word " * 3000)).tables
        self.assertGreater(len(table.rows), 3)
        self.assertTrue(all(len(r["text"]) <= extract.MAX_PASSAGE_CHARS for r in table.rows))
        self.assertEqual(" ".join(r["text"] for r in table.rows).split(), ["word"] * 3000, "nothing was lost in the split")

    def test_sqlite_is_staged_table_by_table(self):
        staged = self.stage("a.sqlite", sqlite_bytes())
        self.assertEqual([t.name for t in staged.tables], ["blobs", "notes", "orders"])
        orders = staged.tables[2]
        self.assertEqual([(c["name"], c["type"]) for c in orders.columns], [("id", "integer"), ("customer", "string"), ("total", "decimal"), ("placed", "date")])
        self.assertEqual(orders.rows[1], {"id": 2, "customer": "Bo", "total": "20", "placed": "2026-03-02"})
        self.assertEqual(staged.tables[0].rows[0]["data"], "[binary, 2 bytes]", "a binary value is never staged as bytes")

    def test_a_sqlite_database_is_opened_read_only_and_nothing_can_be_written(self):
        data = sqlite_bytes()
        conn = extract._read_only_connection(data)
        for statement in ("INSERT INTO notes VALUES ('x')", "DELETE FROM notes", "CREATE TABLE t (a)", "DROP TABLE notes", "ATTACH DATABASE ':memory:' AS other", "PRAGMA query_only = OFF"):
            with self.subTest(statement), self.assertRaises(sqlite3.DatabaseError):
                conn.execute(statement)
        self.assertEqual(conn.execute("SELECT count(*) FROM notes").fetchone()[0], 1, "and the data is as it was")
        conn.close()

    def test_a_sqlite_trigger_or_view_in_the_upload_never_runs(self):
        data = sqlite_bytes(("CREATE TABLE a (x)", "INSERT INTO a VALUES (1)", "CREATE TABLE log (what)", "CREATE VIEW v AS SELECT * FROM a",
                             "CREATE TRIGGER t AFTER INSERT ON a BEGIN INSERT INTO log VALUES ('fired'); END"))
        staged = self.stage("t.db", data)
        self.assertEqual({t.name: len(t.rows) for t in staged.tables}, {"a": 1, "log": 0}, "the view is not staged and the trigger never fired: log is still empty")

    def test_a_damaged_sqlite_file_is_refused_not_crashed(self):
        data = bytearray(sqlite_bytes())
        data[100:200] = b"\xff" * 100
        with self.assertRaises(extract.Rejected):
            self.stage("bad.sqlite", bytes(data[:4096]))

    def test_a_pdf_that_is_encrypted_or_has_no_text_is_refused_with_why(self):
        from pypdf import PdfReader, PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(200, 200)
        blank = io.BytesIO()
        writer.write(blank)
        with self.assertRaises(extract.Rejected) as caught:
            self.stage("blank.pdf", blank.getvalue())
        self.assertIn("scanned", caught.exception.message)
        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(fixture("report.pdf"))))
        writer.encrypt("secret")
        locked = io.BytesIO()
        writer.write(locked)
        with self.assertRaises(extract.Rejected) as caught:
            self.stage("locked.pdf", locked.getvalue())
        self.assertIn("password-protected", caught.exception.message)

    def test_an_office_file_with_a_document_type_declaration_is_not_opened(self):
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            z.writestr("word/document.xml", '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaa">]><d>&a;</d>')
        with self.assertRaises(extract.Rejected) as caught:
            self.stage("bomb.docx", buffer.getvalue())
        self.assertIn("document type declaration", caught.exception.message)

    def test_a_zip_that_expands_far_beyond_its_size_is_not_opened(self):
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", "<d/>")
        with patch.object(extract, "MAX_UNZIPPED", 3):
            with self.assertRaises(extract.Rejected) as caught:
                self.stage("big.docx", buffer.getvalue())
        self.assertIn("expands", caught.exception.message)

    def test_what_staging_cuts_is_said_not_silently_dropped(self):
        with patch.object(extract, "MAX_ROWS", 2), patch.object(extract, "MAX_COLUMNS", 3):
            staged = self.stage("data.csv", CSV)
        self.assertTrue(staged.tables[0].truncated)
        self.assertEqual(len(staged.tables[0].rows), 2)
        self.assertEqual(len(staged.tables[0].columns), 3)
        self.assertTrue(any("first 2 are staged" in n for n in staged.notes), staged.notes)
        self.assertTrue(any("5 columns" in n for n in staged.notes), staged.notes)
        with patch.object(extract, "MAX_PASSAGES", 1):
            staged = self.stage("n.txt", TEXT)
        self.assertTrue(any("first 1 are staged" in n for n in staged.notes))


class StagingAndDeleteTests(TestCase):
    def test_the_staged_rows_are_stored_with_the_document(self):
        document = services.upload(ALICE, "sales.xlsx", fixture("sales.xlsx"))
        tables = {t.name: t for t in document.tables.all()}
        self.assertEqual(sorted(tables), ["q_one_sales", "targets"])
        self.assertEqual(tables["q_one_sales"].row_count, 2)
        self.assertEqual(tables["q_one_sales"].rows[1]["region"], "South")

    def test_staging_notes_are_kept_with_the_document_and_told_to_the_model(self):
        with patch.object(extract, "MAX_ROWS", 1):
            document = services.upload(ALICE, "data.csv", CSV)
        self.assertTrue(document.notes)
        schema = sources.build(document).schema
        self.assertTrue(any("first 1 are staged" in n for n in schema.notes), schema.notes)

    def test_deleting_removes_the_stored_file_and_every_staged_row(self):
        document = services.upload(ALICE, "sales.xlsx", fixture("sales.xlsx"))
        other = services.upload(ALICE, "other.csv", CSV)
        self.assertEqual(DocumentTable.objects.filter(document_id=document.pk).count(), 2)
        key = services.remove(ALICE, document.pk)
        self.assertEqual(key, f"doc-{document.pk}")
        self.assertFalse(Document.objects.filter(pk=document.pk).exists(), "the stored file is gone")
        self.assertEqual(DocumentTable.objects.filter(document_id=document.pk).count(), 0, "and so is every staged row")
        self.assertTrue(Document.objects.filter(pk=other.pk).exists() and other.tables.count() == 1, "another document is untouched")
        self.assertIsNone(integrations.get(key), "the source no longer exists to the integration seam")

    def test_deleting_someone_elses_document_deletes_nothing(self):
        document = services.upload(ALICE, "a.csv", CSV)
        self.assertIsNone(services.remove(BOB, document.pk))
        self.assertIsNone(services.remove("", document.pk))
        self.assertTrue(Document.objects.filter(pk=document.pk).exists())
        self.assertEqual(document.tables.count(), 1)


class IsolationTests(TestCase):
    """Per user: a document exists for its owner and for nobody else, in every way it can be reached."""

    def setUp(self):
        self.alice = services.upload(ALICE, "alice.csv", CSV)
        self.bob = services.upload(BOB, "bob.csv", CSV)
        self.alice_key, self.bob_key = services.key_of(self.alice.pk), services.key_of(self.bob.pk)

    def test_listing_is_the_viewers_own(self):
        self.assertEqual([d["name"] for d in services.listing(ALICE_SCOPE)], ["alice.csv"])
        self.assertEqual([d["name"] for d in services.listing(BOB_SCOPE)], ["bob.csv"])
        self.assertEqual(services.listing(Scope("anonymous", frozenset(), owner_sub="")), [], "nobody signed in has none")
        self.assertEqual([d["name"] for d in services.listing(PUBLIC)], [], "the public scope lists no other owner's documents (#517)")
        self.assertEqual([i.key for i in sources.PROVIDER.list(PUBLIC)], [])

    def test_the_source_is_readable_by_its_owner_and_nobody_else(self):
        mine, theirs = integrations.get(self.alice_key), integrations.get(self.bob_key)
        self.assertTrue(integrations.readable(mine, ALICE_SCOPE))
        self.assertFalse(integrations.readable(mine, BOB_SCOPE))
        self.assertFalse(integrations.readable(theirs, ALICE_SCOPE))
        self.assertFalse(integrations.readable(mine, PUBLIC), "a public-only scope reads the demo identity's documents, not a signed-in person's (#517)")
        self.assertEqual(mine.read("passage", BOB_SCOPE).rows, [], "a read by anyone else returns nothing, even called directly")
        self.assertEqual(mine.read("passage", PUBLIC).rows, [])

    def test_another_persons_document_is_not_in_their_catalog(self):
        keys = [i.key for i in integrations.catalog(ALICE_SCOPE, dynamic=True)]
        self.assertIn(self.alice_key, keys)
        self.assertNotIn(self.bob_key, keys)
        self.assertNotIn(self.alice_key, [i.key for i in integrations.catalog(ALICE_SCOPE)], "the registered catalog (the selector, the help guide) never lists documents")

    def test_the_owner_may_not_change_it_while_viewing_as_the_public_role(self):
        as_public = Scope("anonymous", frozenset({"devops"}), public_only=True, owner_sub=ALICE)
        self.assertFalse(integrations.readable(integrations.get(self.alice_key), as_public), "viewing as the public role sees the demo set, not their own file (#517)")
        self.assertNotIn(self.alice_key, [d["key"] for d in services.listing(as_public)])
        self.assertFalse(any(d["editable"] for d in services.listing(as_public)), "nobody viewing as the public role may change a document")

    def test_there_is_no_public_switch(self):
        """#395: no per-document public/private distinction: no switch, no column, no key on the tile; the public board's eligibility does not depend on one."""
        self.assertFalse(hasattr(services, "set_public"))
        self.assertNotIn("public", [f.name for f in Document._meta.get_fields()])
        self.assertNotIn(self.alice_key, [d["key"] for d in services.listing(BOB_SCOPE)])
        self.assertNotIn("public", services.listing(ALICE_SCOPE)[0])


class PublicBoardTests(TestCase):
    """On a public-only scope only the demo identity's documents are eligible (#517). A signed-in person's file is absent from the listing, unreadable through the seam, and absent from Provider.list. Owner paths are unchanged."""

    def setUp(self):
        self.owned = services.upload(ALICE, "board.csv", CSV)
        self.demo = services.upload(services.DEMO_OWNER, "demo.csv", CSV)
        self.owned_key = services.key_of(self.owned.pk)
        self.demo_key = services.key_of(self.demo.pk)

    def test_another_owners_document_is_invisible_and_unreadable_on_the_public_scope(self):
        self.assertNotIn(self.owned_key, [d["key"] for d in services.listing(PUBLIC)])
        self.assertEqual(integrations.get(self.owned_key).read("data", PUBLIC).rows, [])
        self.assertFalse(integrations.readable(integrations.get(self.owned_key), PUBLIC))
        self.assertNotIn(self.owned_key, [i.key for i in sources.PROVIDER.list(PUBLIC)])
        as_public = Scope("anonymous", frozenset({"devops"}), public_only=True, owner_sub=ALICE)
        self.assertEqual([d["name"] for d in services.listing(as_public)], ["demo.csv"], "a signed-in person viewing as the public role sees the demo set")
        self.assertFalse(integrations.readable(integrations.get(self.owned_key), as_public))
        self.assertNotIn(self.owned_key, [i.key for i in sources.PROVIDER.list(as_public)])
        self.assertFalse(any(d["editable"] for d in services.listing(as_public)))

    def test_the_demo_identitys_documents_are_listed_and_readable_on_the_public_scope(self):
        listed = services.listing(PUBLIC)
        self.assertEqual([d["name"] for d in listed], ["demo.csv"])
        self.assertFalse(listed[0]["editable"], "a public scope that is not a live kiosk session cannot delete")
        self.assertNotIn("public", listed[0], "no per-document visibility state")
        source = integrations.get(self.demo_key)
        self.assertTrue(source.public)
        self.assertTrue(integrations.readable(source, PUBLIC))
        self.assertEqual(len(source.read("data", PUBLIC).rows), 3)
        self.assertEqual([i.key for i in sources.PROVIDER.list(PUBLIC)], [self.demo_key])
        self.assertEqual(documents_in(integrations.catalog(PUBLIC, dynamic=True)), [self.demo_key])

    def test_owner_listing_and_read_paths_are_unchanged(self):
        self.assertEqual([d["name"] for d in services.listing(ALICE_SCOPE)], ["board.csv"])
        self.assertTrue(services.listing(ALICE_SCOPE)[0]["editable"])
        self.assertEqual(services.listing(BOB_SCOPE), [])
        self.assertEqual([d["name"] for d in services.listing(Scope("owner", frozenset({"devops", "finance", "prism", "canopy"}), owner_sub=services.DEMO_OWNER))], ["demo.csv"])
        owned = integrations.get(self.owned_key)
        self.assertTrue(integrations.readable(owned, ALICE_SCOPE))
        self.assertEqual(len(owned.read("data", ALICE_SCOPE).rows), 3)
        self.assertFalse(integrations.readable(owned, BOB_SCOPE))
        self.assertFalse(integrations.readable(integrations.get(self.demo_key), ALICE_SCOPE))
        self.assertEqual([i.key for i in sources.PROVIDER.list(ALICE_SCOPE)], [self.owned_key])
        self.assertEqual([i.key for i in sources.PROVIDER.list(BOB_SCOPE)], [])
