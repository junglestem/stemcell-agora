"""Declaration detector, durable measurements, and issue synchronization."""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase

from apps.commondata.checks import declaration_conformance
from apps.commondata.collector import conformance as guard
from apps.commondata.collector.catalog import RECORD_DATES
from apps.commondata.collector.conformance_issues import CREDENTIAL_ENV, GITHUB_ISSUES, IssueSink
from apps.commondata.collector.http import Response
from apps.commondata.collector.schedule import cycle, housekeep
from apps.commondata.collector.stage import Outcome, Record
from config.testkit import World


NOW = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)


def shape(*paths):
    return {
        "currents": 2, "cycles": 1, "sampled": 2, "paths_truncated": False,
        "fields": {path: [2, 0, "string"] for path in paths},
    }


def wrapped_shape(wrapper):
    observed = shape(wrapper, f"{wrapper}.Id", f"{wrapper}.MetaData", f"{wrapper}.MetaData.LastUpdatedTime")
    observed["fields"][wrapper][-1] = "object"
    observed["fields"][f"{wrapper}.MetaData"][-1] = "object"
    return observed


class DeclarationCheckTests(SimpleTestCase):
    def test_shipped_inventory_passes_static_validation(self):
        self.assertEqual(declaration_conformance(), [])

    def test_clock_in_catalog_shape_is_independent_of_projection(self):
        observed = shape("updated_at", "id")
        projections = {("github", "repository"): {"id": ("id",)}}
        with patch("apps.commondata.collector.declarations.payload_shapes", return_value={"github": {"repository": observed}}), \
                patch("apps.commondata.collector.declarations.field_minimum", return_value={}), \
                patch("apps.moab.services.staged_projection_paths", return_value=projections):
            self.assertEqual(declaration_conformance(), [])
            del observed["fields"]["updated_at"]
            self.assertIn("date path", declaration_conformance()[0].msg)

    def test_wrapped_clock_uses_observed_structure(self):
        for wrapper in ("Invoice", "WrapperKeyUnseenInCatalog"):
            raw = {"quickbooks": {"recurringtransaction": wrapped_shape(wrapper)}}
            with patch("apps.commondata.collector.declarations.payload_shapes", return_value=raw), \
                    patch("apps.commondata.collector.declarations.field_minimum", return_value={}):
                self.assertEqual(declaration_conformance(), [])
                del raw["quickbooks"]["recurringtransaction"]["fields"][f"{wrapper}.MetaData.LastUpdatedTime"]
                self.assertIn("date path", declaration_conformance()[0].msg)

    def test_authored_bad_shape_and_field_metadata_fail(self):
        raw = {"quickbooks": {"taxclassification": shape("Id")}}
        projection = {("quickbooks", "taxclassification"): {"updated": ("missing",)}}
        expectations = {"quickbooks": {"taxclassification": {"updated": {"path": "missing", "minimum_presence": 0.2}}}}
        with patch("apps.commondata.collector.declarations.payload_shapes", return_value=raw), \
                patch("apps.commondata.collector.declarations.field_minimum", return_value=expectations), \
                patch("apps.moab.services.staged_projection_paths", return_value=projection):
            self.assertIn("absent", declaration_conformance()[0].msg)
            raw["quickbooks"]["taxclassification"]["fields"]["missing"] = [2, 0, "string"]
            expectations["quickbooks"]["taxclassification"]["updated"]["minimum_presence"] = None
            self.assertIn("invalid conditional", declaration_conformance()[0].msg)
            raw["quickbooks"]["taxclassification"]["fields"]["missing"] = [3, 0, "string"]
            self.assertIn("invalid staged field inventory", declaration_conformance()[0].msg)

    def test_web_startup_does_not_import_measurement(self):
        environ = {**os.environ, "AGORA_PROCESS_ROLE": "web", "DJANGO_SETTINGS_MODULE": "config.settings"}
        check = (
            "import sys; from config.wsgi import application; "
            "assert 'apps.commondata.collector.conformance' not in sys.modules"
        )
        subprocess.run([sys.executable, "-c", check], env=environ, check=True, timeout=15)

    def test_missing_clock_no_data_dateless_and_conditional_paths(self):
        observed = shape("updated_at", "optional")
        projection = {"optional": ("optional",)}
        conditional = {"github": {"repository": {"optional": {"path": "optional", "minimum_presence": 0.5}}}}
        with patch.object(guard, "field_minimum", return_value=conditional):
            findings = dict(guard.measure("github", "repository", observed, projection, [{"optional": 1}, {}]))
            self.assertEqual(findings["clock"]["present"], 0)
            self.assertEqual(findings["shape-path:updated_at"]["inventory_present"], 2)
            self.assertIsNone(findings["projection-path:optional"])
            findings = dict(guard.measure("github", "repository", observed, projection, [{}, {}]))
            self.assertEqual(findings["projection-path:optional"]["expectation"], 0.5)
            self.assertEqual(guard.classify(findings["projection-path:optional"]), "decision")
        self.assertEqual(dict(guard.measure("github", "repository", observed, projection, [])), {})
        self.assertNotIn("clock", dict(guard.measure("quickbooks", "taxclassification", shape("Id"), {}, [{"Id": "1"}])))

    def test_classification_requires_unique_case_only_evidence(self):
        self.assertEqual(guard.classify({"paths": ("name",), "case_only_alternatives": ["Name"]}), "correction")
        self.assertEqual(guard.classify({"paths": ("name",), "case_only_alternatives": ["Name", "NAME"]}), "decision")
        self.assertEqual(guard.classify({"paths": ("name",), "case_only_alternatives": ["title"]}), "decision")
        self.assertEqual(guard.classify({}), "decision")


class IssueFixture:
    def __init__(self):
        self.issues = {}
        self.writes = []
        self.disconnect_after_create = False

    def __call__(self, method, url, **kwargs):
        assert kwargs["headers"]["Authorization"] == "Bearer fixture"
        assert url == GITHUB_ISSUES or url.startswith(GITHUB_ISSUES + "/")
        if method == "GET":
            return Response(200, json.dumps(list(self.issues.values())))
        payload = kwargs["json"]
        self.writes.append((method, payload))
        if method == "POST":
            number = len(self.issues) + 1
            self.issues[number] = dict(payload, number=number, state="open")
            if self.disconnect_after_create:
                self.disconnect_after_create = False
                raise OSError("fixture disconnected after accepting POST")
            return Response(201, json.dumps(self.issues[number]))
        number = int(url.rsplit("/", 1)[-1])
        self.issues[number].update(payload)
        return Response(200, json.dumps(self.issues[number]))


class CollectorConformanceTests(TestCase):
    def setUp(self):
        self.world = World()
        self.now = NOW
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
        self.sql("""
            UPDATE collector_integration SET enabled = true, cadence_seconds = 1, cadence_mode = 'manual'
            WHERE integration_key = 'homeassistant'
        """)

    def sql(self, query, args=()):
        with connection.cursor() as cursor:
            cursor.execute(query, args)
            if cursor.description is not None:
                return cursor.fetchall()

    def capture(self, stamps, *, extra_records=(), **fields):
        records = [
            Record("state", f"sensor.fixture_{index}", ({"last_updated": stamp} if stamp else {}) | fields)
            for index, stamp in enumerate(stamps)
        ]
        outcome = Outcome([*records, *extra_records], complete_datasets={"state"})
        registry = {"homeassistant": SimpleNamespace(poll=lambda *_args, **_kwargs: outcome)}
        self.assertTrue(cycle(
            connection, now=self.now, registry=registry, environ={"HOMEASSISTANT_TOKEN": "fixture"},
            completed=lambda: self.now,
        ))
        # Staging timestamps use PostgreSQL's wall clock. Advance them with
        # the same simulated clock as the run ledger for daily guard tests.
        self.sql("UPDATE facts_record_current SET last_staged_at = %s WHERE last_staged_at = now()", (self.now,))
        return json.loads(self.sql("""
            SELECT (dataset_gate -> 'state')::text FROM collector_run ORDER BY id DESC LIMIT 1
        """)[0][0])

    def measure_housekeeping(self, now, version="fixture", shapes=None):
        shape_book = {"homeassistant": {"state": shape("last_updated")}} if shapes is None else shapes
        with patch.dict(os.environ, {"AGORA_PROCESS_ROLE": "collector", CREDENTIAL_ENV: ""}), \
                patch.object(guard, "declarations", return_value=(shape_book, {}, version)), \
                patch.object(guard, "datasets", return_value={"homeassistant": {"state"}}):
            housekeep(connection, now)

    def flag(self, defect):
        return self.sql("""
            SELECT classification, measurement::text, closed_at, issue_number, issue_pending
            FROM collector_conformance_flag WHERE integration_key = 'homeassistant' AND dataset = 'state'
              AND defect = %s
        """, (defect,))

    def test_mixed_capture_persists_evidence_and_daily_guard_measures(self):
        counts = self.capture([None, "2020-01-01", NOW.isoformat()])
        self.assertEqual(counts, {
            "returned": 3, "staged": 1, "refused": 2, "policy": 1,
            "declaration": 1, "invalid-clock": 0, "scope": 0, "complete": True,
        })
        self.measure_housekeeping(NOW)
        classification, raw, closed, _, pending = self.flag("gate-clock")[0]
        self.assertEqual(classification, "decision")
        self.assertIsNone(closed)
        self.assertTrue(pending)
        evidence = json.loads(raw)
        self.assertEqual(evidence["returned"], 3)
        self.assertEqual(evidence["declaration_share"], 1 / 3)
        self.assertEqual(evidence["policy_share"], 1 / 3)
        self.assertEqual(evidence["refused_share"], 2 / 3)
        with connection.cursor() as cursor:
            self.assertEqual(guard.health_state(cursor), {"open_flags": 1, "open_flags_pending_filing": 1})

    def test_empty_and_all_policy_are_healthy(self):
        self.assertEqual(self.capture([])["returned"], 0)
        self.now += timedelta(minutes=5)
        self.assertEqual(self.capture(["2020-01-01"])["policy"], 1)
        self.measure_housekeeping(self.now)
        self.assertEqual(self.flag("gate-clock"), [])

    def test_all_refused_and_remeasurement_updates_then_closes_same_issue(self):
        counts = self.capture([None])
        self.assertEqual((counts["returned"], counts["staged"], counts["declaration"]), (1, 0, 1))
        self.measure_housekeeping(self.now)
        fixture = IssueFixture()
        guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
        self.assertEqual(self.flag("gate-clock")[0][3:], (1, False))
        self.now += timedelta(minutes=5)
        self.capture([None, None])
        self.measure_housekeeping(self.now)
        self.assertEqual(json.loads(self.flag("gate-clock")[0][1])["declaration"], 1)
        # The catalog deploy triggers a new measurement within the same day.
        self.measure_housekeeping(self.now, version="revised-fixture")
        guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
        self.assertIn('"declaration": 2', fixture.issues[1]["body"])
        self.now += timedelta(days=1)
        self.capture([self.now.isoformat()])
        self.measure_housekeeping(self.now, version="revised-fixture")
        guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
        self.assertEqual(len(self.flag("gate-clock")), 1)
        self.assertIsNotNone(self.flag("gate-clock")[0][2])
        self.assertEqual([method for method, _ in fixture.writes], ["POST", "PATCH", "PATCH"])
        self.assertEqual(fixture.issues[1]["state"], "closed")

    def test_a_good_capture_in_the_same_window_can_close_the_flag_on_the_next_pass(self):
        self.capture([None])
        self.now += timedelta(minutes=5)
        self.capture([self.now.isoformat()])
        self.measure_housekeeping(self.now)
        self.assertIsNone(self.flag("gate-clock")[0][2])
        self.measure_housekeeping(self.now + timedelta(days=1))
        self.assertIsNotNone(self.flag("gate-clock")[0][2])

    def test_absent_shape_is_a_finding_until_observed_and_declared(self):
        self.measure_housekeeping(self.now, shapes={})
        self.assertIsNone(self.flag("incomplete-declaration")[0][2])
        self.now += timedelta(minutes=5)
        self.measure_housekeeping(self.now, version="shape-added")
        self.assertIsNone(self.flag("incomplete-declaration")[0][2])
        self.now += timedelta(days=1)
        self.capture([self.now.isoformat()])
        self.measure_housekeeping(self.now, version="shape-added")
        self.assertIsNotNone(self.flag("incomplete-declaration")[0][2])

    def test_preexisting_projection_finding_persists_and_ambiguous_post_is_recovered(self):
        shapes = {"quickbooks": {"taxclassification": shape("Id")}}
        projection = {("quickbooks", "taxclassification"): {"updated": ("MetaData.LastUpdatedTime",)}}
        with patch.dict(os.environ, {"AGORA_PROCESS_ROLE": "collector", CREDENTIAL_ENV: ""}), \
                patch.object(guard, "declarations", return_value=(shapes, projection, "fixture")), \
                patch.object(guard, "datasets", return_value={"quickbooks": {"taxclassification"}}):
            housekeep(connection, NOW)
        self.assertEqual(declaration_conformance(), [])
        fixture = IssueFixture()
        fixture.disconnect_after_create = True
        guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
        guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
        self.assertEqual(list(fixture.issues), [1])
        self.assertIn('"present": 0', fixture.issues[1]["body"])
        self.assertIn("conformance-classification: decision", fixture.issues[1]["body"])

    def test_widening_files_once_and_does_not_break_health(self):
        fixture = IssueFixture()
        fixture.disconnect_after_create = True
        for _ in range(3):
            self.capture([self.now.isoformat()], newly_offered=0)
            self.measure_housekeeping(self.now)
            guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
            self.now += timedelta(days=1)
        self.assertEqual(len(fixture.issues), 1)
        self.assertIn("Data Dictionary", fixture.issues[1]["body"])
        self.assertIn("conformance-classification: widening", fixture.issues[1]["body"])
        with connection.cursor() as cursor:
            self.assertEqual(guard.health_state(cursor)["open_flags"], 0)

    def test_uncatalogued_endpoint_files_a_docs_issue(self):
        self.capture([self.now.isoformat()], extra_records=[Record("new_dataset", "fixture", {"name": "row"})])
        self.measure_housekeeping(self.now)
        fixture = IssueFixture()
        guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
        self.assertEqual(len(fixture.issues), 1)
        self.assertIn("Documentation update: homeassistant/new_dataset", fixture.issues[1]["title"])

    def test_established_field_loss_breaks_api_and_requests_decision(self):
        from apps.commondata.capture_health import list_capture_health

        shapes = {"homeassistant": {"state": shape("last_updated", "established", "never", "sparse")}}
        for index in range(5):
            fields = {"established": 0} if index < 2 else {}
            if index == 0:
                fields["sparse"] = 0
            self.capture([self.now.isoformat()], **fields)
            self.measure_housekeeping(self.now, shapes=shapes)
            self.assertEqual(bool(self.flag("narrowing:field:established")), index == 4)
            self.now += timedelta(days=1)
        self.assertEqual(self.flag("narrowing:field:sparse"), [])
        self.assertEqual(self.flag("narrowing:field:never"), [])
        row = next(row for row in list_capture_health(include_dataset_coverage=False) if row["key"] == "homeassistant")
        self.assertEqual(row["badges"][0]["value"], "Broken")
        fixture = IssueFixture()
        guard.sync_issues(connection, IssueSink("fixture", transport=fixture))
        self.assertIn("Owner decision required", fixture.issues[1]["body"])
        self.capture([self.now.isoformat()], established=0)
        self.measure_housekeeping(self.now, shapes=shapes)
        self.assertIsNotNone(self.flag("narrowing:field:established")[0][2])

    def test_endpoint_loss_requires_continued_asking(self):
        for _ in range(2):
            self.capture([self.now.isoformat()])
            self.measure_housekeeping(self.now)
            self.now += timedelta(days=1)
        self.capture([])
        self.measure_housekeeping(self.now)
        for _ in range(3):
            self.now += timedelta(days=1)
            self.measure_housekeeping(self.now)
            self.assertEqual(self.flag("narrowing:endpoint"), [])
        for index in range(3):
            self.now += timedelta(days=1)
            self.capture([])
            self.measure_housekeeping(self.now)
            self.assertEqual(bool(self.flag("narrowing:endpoint")), index == 2)

    def test_housekeeping_does_not_run_web_measurement(self):
        with patch.dict(os.environ, {"AGORA_PROCESS_ROLE": "web"}), patch.object(guard, "run") as run:
            housekeep(connection, self.now)
        run.assert_not_called()
