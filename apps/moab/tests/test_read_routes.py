"""Two read routes. An in-window query stays on the shed. A query whose explicit end asks for a day before the barrier is read from the source and is not staged."""
import json
import os
from datetime import date, datetime, timedelta, timezone
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.db import ProgrammingError, connection, connections
from django.test import SimpleTestCase

from apps.commondata.collector.date_bound import fact, reader, reads_live
from apps.commondata.collector.errors import BudgetExhausted, PollError
from apps.commondata.collector.http import Http, Response
from apps.commondata.collector.pollers import REGISTRY, analytics, quickbooks
from apps.commondata.collector.pollers.qbo_auth import KEY_ENV, TOKEN_URL
from apps.commondata.collector.source_requests import serve_one
from apps.commondata.tests.test_heartbeat import _ensure_collector_role, _grant_role
from apps.commondata.collector.stage import Record
from apps.commondata.collector.window import barrier_date, cutoff
from apps.commondata.services import barrier_date as routed_barrier
from apps.moab.integrations import DOCUMENT, INTEGRATION, EntityRead, Integration, get
from apps.moab.integrations.generation import Generation, _execute, payload
from apps.moab.integrations.query import Condition, Query, RelativeDay
from apps.moab.integrations.read_route import SHED, SOURCE, choose
from apps.moab.integrations.schema import Entity, Field, Schema
from apps.moab.query_protection import QUERY_SECONDS, read_budget
from apps.moab.read_models.live import read as live_read
from apps.moab.read_models.staged import CATALOG_SURFACES
from apps.moab.scope import Scope
from apps.moab.services import execute_quickbooks_source
from config.testkit import RealCommitTestCase, World

NOW = datetime(2028, 2, 29, 12, tzinfo=timezone.utc)
BARRIER = date(2027, 2, 28)
TODAY = date(2026, 12, 30)
YEAR_AGO = datetime(2026, 12, 30, 15, tzinfo=timezone.utc)


def _entity():
    return Entity("daily_traffic", "Daily traffic.", (
        Field("source_record", "string", "Collector record identifier."),
        Field("date", "date", "Date."),
        Field("sessions", "integer", "Sessions."),
    ))


def _query(where):
    return Query("traffic", "daily_traffic", ("date", "sessions"), where=tuple(where))


def _owner(key="analytics", name="Analytics", kind=INTEGRATION, read_query=None):
    return Integration(
        key=key, display_name=name, domain="sales_marketing", description="Staged data",
        schema=Schema(entities=(_entity(),)), read=lambda entity, scope: EntityRead([], None),
        read_query=read_query, kind=kind,
    )


def _scope():
    return Scope(role="member", read_domains=frozenset({"sales_marketing"}))


def _row(day, sessions):
    return {"date": day, "sessions": sessions, "source_record": day}


class AnswerOutcomeTests(SimpleTestCase):
    def test_empty_source_answer_stays_on_the_canvas_when_it_has_a_statement(self):
        for source, expected in (
            ({"outcome": "stated", "statement": "QuickBooks cannot read that date range."}, "matched"),
            ({"outcome": "zero", "statement": "Read from Analytics as of 2028-02-29T12:00:00+00:00."}, "matched"),
            ({"outcome": "zero"}, "zero"),
            ({"outcome": "unavailable"}, "unavailable"),
        ):
            with self.subTest(source=source):
                generated = Generation(
                    ok=True, integration=_owner(),
                    datasets={"traffic": {"rows": [], "source": source}},
                )
                answer = payload(generated, _scope())
                self.assertEqual(answer["outcome"], expected)
                self.assertEqual(answer["datasets"]["traffic"]["source"], source)


class BarrierTests(SimpleTestCase):
    def test_barrier_is_the_cutoff_day(self):
        self.assertIs(routed_barrier, barrier_date)
        self.assertEqual(barrier_date(NOW), cutoff(NOW).date())
        self.assertEqual(barrier_date(NOW), BARRIER)
        self.assertEqual(barrier_date(YEAR_AGO), date(2025, 12, 30))


class RouteTests(SimpleTestCase):
    def test_no_date_bound_stays_on_the_shed(self):
        self.assertEqual(choose(_query(()), _entity(), now=NOW), SHED)

    def test_explicit_end_on_the_barrier_stays_on_the_shed(self):
        query = _query((
            Condition("date", "gte", "2027-02-28"),
            Condition("date", "lte", "2027-02-28"),
        ))
        self.assertEqual(choose(query, _entity(), now=NOW), SHED)

    def test_in_window_range_stays_on_the_shed(self):
        query = _query((
            Condition("date", "gte", "2027-02-28"),
            Condition("date", "lte", "2028-02-29"),
        ))
        self.assertEqual(choose(query, _entity(), now=NOW), SHED)

    def test_lower_bound_inside_the_window_has_no_source_route(self):
        query = _query((Condition("date", "gte", RelativeDay(7)),))
        self.assertEqual(choose(query, _entity(), now=YEAR_AGO), SHED)

    def test_end_before_the_barrier_uses_the_source(self):
        query = _query((Condition("date", "lte", "2027-02-27"),))
        self.assertEqual(choose(query, _entity(), now=NOW), SOURCE)

    def test_a_range_that_crosses_is_one_source_route(self):
        query = _query((
            Condition("date", "gte", "2027-02-27"),
            Condition("date", "lte", "2028-02-29"),
        ))
        self.assertEqual(choose(query, _entity(), now=NOW), SOURCE)

    def test_an_end_only_query_on_the_barrier_stays_on_the_shed(self):
        query = _query((Condition("date", "lte", "2027-02-28"),))
        self.assertEqual(choose(query, _entity(), now=NOW), SHED)

    def test_a_start_before_the_barrier_without_an_end_stays_on_the_shed(self):
        opened = _query((Condition("date", "gte", "2027-02-27"),))
        self.assertEqual(choose(opened, _entity(), now=NOW), SHED)
        relative = _query((Condition("date", "gte", RelativeDay(400)),))
        self.assertEqual(choose(relative, _entity(), now=YEAR_AGO), SHED)

    def test_a_relative_start_before_the_barrier_with_an_explicit_end_uses_the_source(self):
        query = _query((
            Condition("date", "gte", RelativeDay(400)),
            Condition("date", "lte", "2026-12-30"),
        ))
        self.assertEqual(choose(query, _entity(), now=YEAR_AGO), SOURCE)

    def test_a_contradiction_stays_on_the_shed(self):
        query = _query((
            Condition("date", "gte", "2028-01-01"),
            Condition("date", "lte", "2020-01-01"),
        ))
        self.assertEqual(choose(query, _entity(), now=NOW), SHED)

    def test_other_operators_do_not_select_the_source(self):
        entity = _entity()
        for op, value in (("ne", "2020-01-01"), ("is_null", None), ("not_null", None)):
            with self.subTest(op=op):
                self.assertEqual(choose(_query((Condition("date", op, value),)), entity, now=NOW), SHED)


class ExecuteRouteTests(SimpleTestCase):
    def _run(self, where, *, kind=INTEGRATION, lang="", partial=False):
        shed, source = [], []

        def read_query(query, scope):
            shed.append(query)
            return EntityRead([_row("2027-02-28", 1)], {"outcome": "matched", "stale": False, "mode": "polled"})

        def read_source(owner, query, entity, scope, *, now):
            source.append(query)
            return EntityRead([_row("2027-02-27", 2)], {
                "outcome": "matched", "stale": False, "mode": "source", "cadence_seconds": 0,
                "age_seconds": 0, "staged_at": None, "date_bounded": True, "partial": partial,
                "statement": "Read from Analytics as of 2028-02-29T12:00:00+00:00.",
            })

        owner = _owner(kind=kind, read_query=read_query)
        with patch("apps.moab.integrations.generation.utcnow", return_value=NOW), \
                patch("apps.moab.integrations.generation.read_live", read_source), \
                patch("apps.commondata.collector.stage.stage_records") as stage:
            datasets = _execute([_query(where)], owner, _scope(), lang=lang)
        stage.assert_not_called()
        return datasets, shed, source

    def test_an_in_window_end_is_read_from_the_shed(self):
        datasets, shed, source = self._run((
            Condition("date", "gte", "2027-02-28"),
            Condition("date", "lte", "2028-02-29"),
        ))
        self.assertEqual(len(shed), 1)
        self.assertEqual(source, [])
        self.assertEqual(datasets["traffic"]["rows"], [{"date": "2027-02-28", "sessions": 1}])

    def test_a_barrier_crossing_end_is_read_from_the_source(self):
        datasets, shed, source = self._run((
            Condition("date", "gte", "2027-01-01"),
            Condition("date", "lte", "2027-02-27"),
        ))
        self.assertEqual(shed, [])
        self.assertEqual(len(source), 1)
        self.assertEqual(datasets["traffic"]["source"]["mode"], "source")
        self.assertIn("Read from Analytics", datasets["traffic"]["source"]["statement"])
        self.assertFalse(datasets["traffic"]["source"]["stale"])

    def test_a_partial_source_read_does_not_publish_a_total(self):
        datasets, _, _ = self._run(
            (Condition("date", "lte", "2027-02-27"),),
            lang='root = Stack([tile])\ntile = StatTile("Sessions", "traffic", "sum", "sessions")\n',
            partial=True,
        )
        dataset = datasets["traffic"]
        self.assertEqual(dataset["source"]["outcome"], "unavailable")
        self.assertEqual(dataset["rows"], [])
        self.assertNotIn("figures", dataset)

    def test_a_document_keeps_its_reader(self):
        datasets, shed, source = self._run((Condition("date", "lte", "2020-01-01"),), kind=DOCUMENT)
        self.assertEqual(len(shed), 1)
        self.assertEqual(source, [])
        self.assertEqual(datasets["traffic"]["source"]["mode"], "polled")


class SourceReadTests(SimpleTestCase):
    def test_analytics_poll_uses_the_asked_dates_and_does_not_stage(self):
        bodies = []

        def transport(method, url, **kwargs):
            bodies.append(kwargs.get("json"))
            payload = {"rows": [
                {"dimensionValues": [{"value": "20240115"}], "metricValues": [{"value": "3"}, {"value": "1"}]},
                {"dimensionValues": [{"value": "20260601"}], "metricValues": [{"value": "9"}, {"value": "1"}]},
            ], "rowCount": 2}
            return Response(200, json.dumps(payload).encode())

        with patch.object(analytics, "_key", return_value=("collector@example.test", "pem")), \
                patch.object(analytics, "_access_token", return_value=("token", "assertion")), \
                patch("apps.commondata.collector.stage.stage_records") as stage:
            records, finished, stop = analytics.read_bounded(
                {"GOOGLE_APPLICATION_CREDENTIALS": "{}"}, {"GA_PROPERTY_IDS": "123"},
                http=Http(transport=transport, timeout=90), now=YEAR_AGO, dataset="daily_traffic",
                start=date(2024, 1, 1), end=date(2024, 6, 1), deadline=monotonic() + 30,
            )
        stage.assert_not_called()
        self.assertTrue(finished)
        self.assertEqual(stop, "")
        self.assertEqual(len(bodies), 1)
        self.assertEqual(bodies[0]["dateRanges"], [{"startDate": "2024-01-01", "endDate": "2024-06-01"}])
        self.assertEqual([record.dataset for record in records], ["daily_traffic"])
        self.assertEqual(records[0].payload["dimensions"]["date"], "20240115")

    def test_quickbooks_statement_uses_calendar_dates(self):
        invoice = quickbooks._bounded_statement("Invoice", date(2024, 1, 2), date(2024, 3, 4), 1)
        self.assertIn("TxnDate >= '2024-01-02'", invoice)
        self.assertIn("TxnDate <= '2024-03-04'", invoice)
        self.assertNotIn("Active", invoice)
        self.assertIn("ORDERBY Id", invoice)
        account = quickbooks._bounded_statement("Account", date(2024, 1, 2), date(2024, 3, 4), 1)
        self.assertIn("MetaData.LastUpdatedTime >= '2024-01-02T00:00:00-00:00'", account)
        self.assertIn("MetaData.LastUpdatedTime < '2024-03-05T00:00:00-00:00'", account)
        self.assertIn("Active IN (true, false)", account)
        self.assertIn("ORDERBY Name", account)
        rate = quickbooks._bounded_statement("ExchangeRate", date(2024, 1, 2), date(2024, 1, 2), 1)
        self.assertIn("AsOfDate >= '2024-01-02'", rate)
        self.assertNotIn("ORDERBY", rate)
        self.assertEqual(len({name.lower() for name in quickbooks.SCHEMA_ENTITIES}), len(quickbooks.SCHEMA_ENTITIES))

    def test_quickbooks_poll_does_not_stage(self):
        def transport(method, url, **kwargs):
            self.assertIn("TxnDate >= '2024-01-01'", kwargs["params"]["query"])
            self.assertIn("TxnDate <= '2024-06-01'", kwargs["params"]["query"])
            payload = {"QueryResponse": {"Invoice": [
                {"Id": "1", "TxnDate": "2024-03-01"},
                {"Id": "2", "TxnDate": "2024-12-01"},
            ], "startPosition": 1}}
            return Response(200, json.dumps(payload).encode())

        with patch.object(quickbooks, "access_pair", return_value={"access_token": "a", "refresh_token": "r"}), \
                patch("apps.commondata.collector.stage.stage_records") as stage:
            records, finished, stop = quickbooks.read_bounded(
                {}, {"QBO_REALM_ID": "913", "QBO_ENVIRONMENT": "sandbox"},
                http=Http(transport=transport), now=YEAR_AGO, dataset="invoice",
                start=date(2024, 1, 1), end=date(2024, 6, 1), deadline=monotonic() + 5,
                connection=object(), sleep=lambda seconds: None,
            )
        stage.assert_not_called()
        self.assertTrue(finished)
        self.assertEqual(stop, "")
        self.assertEqual([record.source_record for record in records], ["1"])

    def test_a_source_that_cannot_date_bound_says_so(self):
        def explode(*args, **kwargs):
            raise AssertionError("Http")

        with patch("apps.moab.read_models.live.Http", explode):
            read = live_read(
                _owner("godaddy", "GoDaddy"), _query((Condition("date", "lte", "2020-01-01"),)),
                _entity(), _scope(), now=NOW,
            )
        self.assertFalse(read.source["date_bounded"])
        self.assertNotEqual(read.source["outcome"], "unavailable")
        self.assertEqual(read.rows, [])
        self.assertIn("GoDaddy", read.source["statement"])
        self.assertIn("does not accept a date range", read.source["statement"])

    def test_demo_data_is_not_a_live_poll(self):
        def explode(*args, **kwargs):
            raise AssertionError("Http")

        with patch("apps.moab.read_models.live.Http", explode), \
                patch.object(quickbooks, "read_bounded", side_effect=AssertionError("live")):
            read = live_read(
                _owner("quickbooks_demo", "QuickBooks demo"),
                _query((Condition("date", "lte", "2020-01-01"),)), _entity(), _scope(), now=NOW,
            )
        self.assertIn("sample data", read.source["statement"])
        self.assertIn("no live company API", read.source["statement"])
        self.assertFalse(read.source["date_bounded"])

    def test_live_read_uses_a_short_http_timeout_and_reports_provenance(self):
        seen = {}

        def fake_http(*args, **kwargs):
            seen["timeout"] = kwargs.get("timeout")

            class Guard:
                def request(self, *args, **kwargs):
                    raise AssertionError("request")

            return Guard()

        def fake_read(*args, **kwargs):
            seen["read"] = True
            return [], True, ""

        with patch("apps.moab.read_models.live.Http", fake_http), \
                patch("apps.moab.read_models.live._load", return_value=({}, {"GA_PROPERTY_IDS": "123"}, None)), \
                patch.object(analytics, "read_bounded", fake_read):
            read = live_read(
                _owner(), _query((
                    Condition("date", "gte", "2020-01-01"),
                    Condition("date", "lte", "2020-06-01"),
                )), _entity(), _scope(), now=NOW,
            )
        self.assertEqual(seen["timeout"], 20)
        self.assertTrue(seen["read"])
        self.assertTrue(read.source["date_bounded"])
        self.assertIsNone(read.source["staged_at"])
        self.assertFalse(read.source["stale"])
        self.assertEqual(read.source["cadence_seconds"], 0)
        self.assertEqual(read.source["age_seconds"], 0)
        self.assertIn("Read from Analytics as of", read.source["statement"])

    def test_source_token_and_report_share_one_deadline(self):
        elapsed = 0
        calls = []

        def clock():
            return elapsed

        def transport(method, url, *, timeout, **kwargs):
            nonlocal elapsed
            calls.append((url, timeout[1]))
            elapsed += min(18, timeout[1])
            if timeout[1] < 18:
                raise TimeoutError
            if url == analytics.TOKEN_URL:
                return Response(200, '{"access_token": "sample"}')
            return Response(200, '{"rows": []}')

        credentials = {"GOOGLE_APPLICATION_CREDENTIALS": "sample"}
        with patch("apps.moab.read_models.live.monotonic", clock), \
                patch.object(analytics, "monotonic", clock), \
                patch("apps.commondata.collector.http._live", transport), \
                patch("apps.moab.read_models.live._load", return_value=(credentials, {"GA_PROPERTY_IDS": "123"}, None)), \
                patch.object(analytics, "_key", return_value=("sample@example.com", "sample")), \
                patch.object(analytics.jwt, "encode", return_value="assertion"):
            read = live_read(
                _owner(), _query((Condition("date", "lte", "2020-01-01"),)), _entity(), _scope(), now=NOW,
            )

        self.assertEqual(elapsed, 20)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], (analytics.TOKEN_URL, 20))
        self.assertTrue(calls[1][0].endswith(":runReport"))
        self.assertEqual(calls[1][1], 2)
        self.assertEqual(read.rows, [])
        self.assertIn("The read stopped when its time budget ended.", read.source["statement"])

    def test_source_deadline_interrupts_a_blocking_transport(self):
        completed = False

        def transport(*args, **kwargs):
            nonlocal completed
            sleep(0.5)
            completed = True
            return Response(200)

        http = Http(transport=transport, deadline=monotonic() + 0.05)
        with self.assertRaises(BudgetExhausted):
            http.request("GET", "https://example.com")
        self.assertFalse(completed)

    def test_a_stopped_poll_says_the_budget_ended(self):
        def fake_read(*args, **kwargs):
            return [], False, "budget"

        with patch("apps.moab.read_models.live.Http", lambda *args, **kwargs: object()), \
                patch("apps.moab.read_models.live._load", return_value=({}, {}, None)), \
                patch.object(analytics, "read_bounded", fake_read):
            read = live_read(
                _owner(), _query((Condition("date", "lte", "2020-01-01"),)), _entity(), _scope(), now=NOW,
            )
        self.assertIn("The read stopped when its time budget ended.", read.source["statement"])
        self.assertFalse(read.source["stale"])

    def test_an_open_start_states_the_substituted_range(self):
        def fake_read(*args, **kwargs):
            self.assertEqual(kwargs["start"], date(2015, 8, 14))
            self.assertEqual(kwargs["end"], date(2027, 2, 27))
            return [Record("daily_traffic", "123:20240115", {
                "property_id": "123",
                "dimensions": {"date": "20240115"},
                "metrics": {"sessions": 4, "totalUsers": 2},
            })], True, ""

        with patch("apps.moab.read_models.live.Http", lambda *args, **kwargs: object()), \
                patch("apps.moab.read_models.live._load", return_value=({}, {}, None)), \
                patch.object(analytics, "read_bounded", fake_read), \
                patch("apps.moab.read_models.live.datetime") as clock:
            clock.now.return_value = NOW
            read = live_read(
                _owner(), _query((Condition("date", "lte", "2027-02-27"),)), _entity(), _scope(), now=NOW,
            )
        self.assertIn("for 2015-08-14 through 2027-02-27", read.source["statement"])
        self.assertIn("as of 2028-02-29T12:00:00+00:00", read.source["statement"])
        self.assertEqual(read.rows[0]["date"], "2024-01-15")
        self.assertEqual(read.rows[0]["sessions"], 4)
        self.assertIsNone(read.total)
        self.assertFalse(read.source["stale"])

    def test_a_quickbooks_token_store_failure_is_a_collector_fact(self):
        with patch("apps.moab.read_models.live._load", return_value=({}, {"QBO_REALM_ID": "913"}, object())), \
                patch.object(quickbooks, "access_pair", side_effect=PollError("qbo_token_store_failed")):
            response = execute_quickbooks_source(object(), {
                "entity": "invoice", "start": None, "end": "2020-01-01",
                "substituted": False, "now": NOW.isoformat(),
            }, monotonic() + 1)
        self.assertFalse(response["source"]["date_bounded"])
        self.assertEqual(response["source"]["outcome"], "stated")
        self.assertIn("collector could not access its company token store", response["source"]["statement"])
        self.assertEqual(response["rows"], [])

    def test_a_quickbooks_handoff_timeout_states_the_budget_blocker(self):
        with patch("apps.moab.read_models.live.request_quickbooks_source", return_value=None), \
                patch("apps.moab.read_models.live._load", side_effect=AssertionError("web credentials")):
            read = live_read(
                get("quickbooks"), Query("bills", "invoice", ("date",)),
                Entity("invoice", "Invoices.", (Field("date", "date", "Date."),)),
                _scope(), now=NOW,
            )
        self.assertEqual(read.source["outcome"], "stated")
        self.assertIn("collector did not return an answer within the source read budget", read.source["statement"])

    def test_every_dataset_is_live_or_states_a_fact(self):
        capable = {"square", "plaid", "github", "meta", "homeassistant", "grafana", "proxmox", "unifi_home"}
        for key, module in REGISTRY.items():
            for dataset in module.DATASETS:
                with self.subTest(key=key, dataset=dataset):
                    if reads_live(key, dataset):
                        self.assertIsNone(fact(key, dataset))
                        self.assertTrue(callable(reader(key)))
                    else:
                        note = fact(key, dataset)
                        self.assertTrue(note and note.strip())
                        self.assertIsNone(reader(key) if key not in {"analytics", "quickbooks"} else None)
            if key in capable:
                self.assertIn("this route does not call", fact(key, "unused"))
        for key, surface in CATALOG_SURFACES.items():
            for entity, (dataset, _spec) in surface.items():
                with self.subTest(surface=key, entity=entity):
                    if reads_live(key, dataset):
                        self.assertIsNone(fact(key, dataset))
                    else:
                        self.assertTrue(fact(key, dataset))
        self.assertFalse(reads_live("quickbooks", "profit_line"))
        self.assertFalse(reads_live("quickbooks", "companyinfo"))
        self.assertFalse(reads_live("quickbooks", "preferences"))
        self.assertIsNone(reader("quickbooks_demo"))
        self.assertIsNone(reader("plaid_demo"))


class ShedTimeoutTests(SimpleTestCase):
    def test_the_shed_does_not_take_the_source_budget(self):
        def read_query(query, scope):
            return EntityRead([_row("2028-02-01", 1)], {"outcome": "matched", "stale": False})

        def explode(*args, **kwargs):
            raise AssertionError("Http")

        owner = _owner(read_query=read_query)
        with patch("apps.moab.integrations.generation.utcnow", return_value=NOW), \
                patch("apps.moab.read_models.live.Http", explode):
            datasets = _execute([_query((
                Condition("date", "gte", "2027-02-28"),
                Condition("date", "lte", "2028-02-29"),
            ))], owner, _scope())
        self.assertEqual(datasets["traffic"]["rows"][0]["sessions"], 1)


class QuickBooksCollectorRouteTests(RealCommitTestCase):
    databases = {"default", "quickbooks_handoff"}

    def _read_as_web(self, query, owner, key):
        stop = Event()
        errors = []

        deadlines = []

        def execute(source_connection, payload, deadline):
            deadlines.append(deadline)
            return execute_quickbooks_source(source_connection, payload, deadline)

        def collector():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET ROLE agora_collector")
                with patch.dict(os.environ, {
                    KEY_ENV: key.decode(), "QBO_CLIENT_ID": "fixture-id", "QBO_CLIENT_SECRET": "fixture-client",
                }):
                    while not stop.is_set():
                        if serve_one(connection, execute):
                            break
                        stop.wait(0.01)
            except Exception as exc:
                errors.append(exc)
            finally:
                connection.close()

        handoff = connections["quickbooks_handoff"]
        for web_connection in (connection, handoff):
            with web_connection.cursor() as cursor:
                cursor.execute("SET ROLE agora_app")
        worker = Thread(target=collector, daemon=True)
        try:
            with self.assertRaises(ProgrammingError), connection.cursor() as cursor:
                cursor.execute("SELECT ciphertext FROM collector_secret.oauth_token FOR UPDATE")
            worker.start()
            with self.assertRaises(ProgrammingError), handoff.cursor() as cursor:
                cursor.execute("SELECT ciphertext FROM collector_secret.oauth_token FOR UPDATE")
            started = monotonic()
            with read_budget():
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
                self.assertTrue(connection.in_atomic_block)
                answer = _execute([query], owner, _scope())["profit"]
        finally:
            stop.set()
            if worker.ident is not None:
                worker.join(timeout=5)
            for web_connection in (connection, handoff):
                with web_connection.cursor() as cursor:
                    cursor.execute("RESET ROLE")
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(deadlines), 1)
        self.assertLess(deadlines[0], started + QUERY_SECONDS)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM public.quickbooks_source_request")
            self.assertEqual(cursor.fetchone()[0], 0)
        return answer

    def test_pre_barrier_profit_line_composes_live_documents_and_current_references(self):
        owner = get("quickbooks")
        query = Query("profit", "profit_line", ("document", "signed_amount"), where=(
            Condition("date", "gte", "2027-02-27"),
            Condition("date", "lte", "2027-12-31"),
        ))
        invoice = {
            "Id": "1", "TxnDate": "2027-03-01", "CurrencyRef": {"value": "USD"},
            "Line": [{"Amount": 100, "DetailType": "SalesItemLineDetail",
                      "SalesItemLineDetail": {"ItemRef": {"value": "5"}}}],
        }
        bill = {
            "Id": "2", "TxnDate": "2027-04-01", "CurrencyRef": {"value": "USD"},
            "Line": [{"Amount": 30, "DetailType": "AccountBasedExpenseLineDetail",
                      "AccountBasedExpenseLineDetail": {"AccountRef": {"value": "8"}}}],
        }
        payloads = {
            "Invoice": [invoice],
            "Bill": [bill],
            "Item": [{"Id": "5", "IncomeAccountRef": {"value": "7"},
                      "MetaData": {"LastUpdatedTime": "2028-01-01T00:00:00Z"}}],
            "Account": [
                {"Id": "7", "AccountType": "Income", "Active": False,
                 "MetaData": {"LastUpdatedTime": "2024-01-01T00:00:00Z"}},
                {"Id": "8", "AccountType": "Expense"},
            ],
        }

        key = Fernet.generate_key()
        node = World().acme_root
        for role in ("agora_app", "agora_collector"):
            self.assertFalse(_ensure_collector_role(role))
        with connection.cursor() as cursor:
            for role in ("agora_app", "agora_collector"):
                _grant_role(cursor, role)
            cursor.execute("""
                INSERT INTO public.collector_integration (integration_key, org_node_id, rbac_domain, settings)
                VALUES ('quickbooks', %s, 'finance', '{"QBO_REALM_ID":"913"}')
            """, (node.pk,))
            cursor.execute("""
                INSERT INTO collector_secret.oauth_token (integration_key, ciphertext)
                VALUES ('quickbooks', %s)
            """, (Fernet(key).encrypt(json.dumps({
                "system": "sandbox-913", "access_token": "expired-fixture-access",
                "refresh_token": "fixture-refresh", "access_expires_at": NOW.isoformat(),
                "refresh_expires_at": None,
            }).encode()),))

        for account_hits_cap in (False, True):
            with self.subTest(account_hits_cap=account_hits_cap):
                requests = []

                refreshed = []

                def transport(method, url, **kwargs):
                    if url == TOKEN_URL:
                        refreshed.append(kwargs["data"]["refresh_token"])
                        return Response(200, json.dumps({
                            "access_token": "fixture-access", "refresh_token": "rotated-fixture-refresh",
                            "expires_in": 3600, "x_refresh_token_expires_in": 7200,
                        }).encode())
                    self.assertEqual(kwargs["headers"]["Authorization"], "Bearer fixture-access")
                    statement = kwargs["params"]["query"]
                    entity = statement.split()[3]
                    requests.append(entity)
                    if entity in {"Item", "Account"}:
                        self.assertIn("WHERE Active IN (true, false)", statement)
                        self.assertNotIn("LastUpdatedTime", statement)
                    else:
                        self.assertIn("TxnDate >= '2027-02-27'", statement)
                        self.assertIn("TxnDate <= '2027-12-31'", statement)
                    return Response(200, json.dumps({"QueryResponse": {entity: payloads.get(entity, [])}}).encode())

                with patch("apps.moab.integrations.generation.utcnow", return_value=NOW), \
                        patch("apps.moab.read_models.live.Http", side_effect=lambda timeout, deadline: Http(
                            timeout=timeout, deadline=deadline, transport=transport)), \
                        patch("apps.moab.read_models.live.PAGE_CAP", 1), \
                        patch.object(quickbooks, "PAGE_SIZE", 2 if account_hits_cap else 1000), \
                        patch("apps.moab.read_models.staged._stored") as shed, \
                        patch("apps.commondata.collector.stage.stage_records") as stage:
                    answer = self._read_as_web(query, owner, key)
                shed.assert_not_called()
                stage.assert_not_called()
                self.assertEqual(refreshed, [] if account_hits_cap else ["fixture-refresh"])
                self.assertEqual(answer["source"]["mode"], "source")
                self.assertIsNone(answer["source"]["staged_at"])
                if account_hits_cap:
                    self.assertEqual(requests, ["Item", "Account"])
                    self.assertEqual(answer["rows"], [])
                    self.assertEqual(answer["source"]["outcome"], "stated")
                    self.assertIn("account references", answer["source"]["statement"])
                else:
                    self.assertCountEqual(requests, [
                        "Item", "Account", "Invoice", "SalesReceipt", "CreditMemo", "RefundReceipt",
                        "Bill", "Purchase", "VendorCredit", "JournalEntry",
                    ])
                    self.assertEqual({row["currency"] for row in answer["rows"]}, {"USD"})
                    self.assertTrue(answer["source"]["date_bounded"])
                    self.assertEqual(answer["source"]["outcome"], "matched")
                    self.assertEqual(
                        {row["document"]: row["signed_amount"] for row in answer["rows"]},
                        {"invoice": 100, "bill": -30},
                    )
        with connection.cursor() as cursor:
            cursor.execute("SELECT ciphertext FROM collector_secret.oauth_token WHERE integration_key = 'quickbooks'")
            pair = json.loads(Fernet(key).decrypt(bytes(cursor.fetchone()[0])))
        self.assertEqual(pair["refresh_token"], "rotated-fixture-refresh")
