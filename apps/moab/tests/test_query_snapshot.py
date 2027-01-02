"""Hidden query snapshots: compiled plans, replayed on the current rows."""
import json
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone as dt_timezone
from importlib import import_module
from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from psycopg.types.json import Jsonb

from apps.commondata.collector.stage import Record
from apps.commondata.services import assign_integration_department
from apps.moab import integrations, query_history, query_snapshot, query_views, smart_board
from apps.moab.documents.services import upload
from apps.moab.boards.models import Pin, UserPreference
from apps.moab.components import descriptors
from apps.moab.composer_client import Completion
from apps.moab.integrations.query import Query
from apps.moab.models import QueryHistory, QueryPlan
from apps.moab.read_models import staged, websites
from apps.moab.tests.test_ask_158 import HOST, _qbo_record, _stage
from apps.tenancy import services as tenancy
from config.testkit import World, member

ASK = "/monitor/analytics/ask/query"
CONTEXT = "/monitor/analytics/context"
POLICY = "/monitor/analytics/smart-board-policy"


class PlanKeyTests(SimpleTestCase):
    def test_the_key_is_the_question_and_selector_set(self):
        first = query_snapshot.plan_key("Show repos", ["github"])
        self.assertEqual(first, query_snapshot.plan_key("  Show repos", ["github", "github"]))
        self.assertEqual(
            query_snapshot.plan_key("Show repos", ["godaddy", "github"]),
            query_snapshot.plan_key("Show repos", ["github", "godaddy"]),
        )
        self.assertNotEqual(first, query_snapshot.plan_key("Show  repos", ["github"]))
        self.assertNotEqual(first, query_snapshot.plan_key("Show repos", ["godaddy"]))


class PlanBackfillTests(TestCase):
    def test_copies_linked_plans_and_preserves_unmatched_entries(self):
        spec = {"keys": ["websites", "github"], "queries": [], "lang": "", "summary": "Legacy"}
        legacy = {"text": "  Status by source ", "hash": "old-fingerprint", "snapshot": spec}
        unmatched = {"hash": "orphaned-fingerprint", "snapshot": spec}
        for source in spec["keys"]:
            QueryHistory.objects.create(owner_sub="viewer", source=source, questions=[legacy, unmatched])

        migration = import_module("apps.moab.migrations.0017_query_plan_cache")
        migration.backfill_plans(apps, connection.schema_editor())

        plan = QueryPlan.objects.get(owner_sub="viewer")
        self.assertEqual(plan.key, query_snapshot.plan_key("Status by source", ["github", "websites"]))
        self.assertEqual(plan.spec, spec)
        for history in QueryHistory.objects.filter(owner_sub="viewer"):
            self.assertEqual(history.questions, [legacy["text"]])
            self.assertEqual(history.unmatched_snapshots, [unmatched])


@override_settings(ALLOWED_HOSTS=[HOST], COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
class QuerySnapshotTests(TestCase):
    def _plan(self, body, owner_sub=None):
        sources = body.get("integrations", body.get("integration"))
        return QueryPlan.objects.get(
            owner_sub=owner_sub or str(self.owner.pk),
            key=query_snapshot.plan_key(body["question"], sources),
        )

    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())

    def setUp(self):
        self.client.force_login(self.owner)

    def _post(self, body, reply, *, clock=None, calls=None):
        made = [] if calls is None else calls

        def complete(messages, **kwargs):
            made.append(messages)
            payload = reply(len(made)) if callable(reply) else reply
            return Completion(json.dumps(payload), "test/model", 0, 0, 0, None)

        stack = [*self._staged_reads(), patch("apps.moab.composer_client.complete", side_effect=complete)]
        if clock is not None:
            stack.append(patch.object(websites, "utcnow", return_value=clock))
            stack.append(patch("apps.moab.integrations.generation.utcnow", return_value=clock))
            stack.append(patch("apps.moab.integrations.query.utcnow", return_value=clock))
        with ExitStack() as exit_stack:
            for item in stack:
                exit_stack.enter_context(item)
            response = self.client.post(ASK, body, content_type="application/json", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json(), made

    def _staged_reads(self):
        return [
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
            patch.object(websites, "connections", {"moab_ro": connection}),
        ]

    def _github_board(self, interpretation="Repositories."):
        return {
            "interpretation": interpretation,
            "queries": [{"id": "repos", "entity": "repository", "select": ["name"]}],
            "lang": (
                'root = Stack([title, repos])\n'
                'title = SectionTitle("Repositories")\n'
                'repos = DataTable("Repositories", "repos", ["name"])'
            ),
        }

    def _stage_repo(self, name):
        _stage("github", [Record("repository", "stemcell-agora", {
            "name": name, "full_name": "junglestem/stemcell-agora",
            "description": "Agora", "default_branch": "main", "private": False,
            "owner": {"login": "junglestem"}, "updated_at": timezone.now().isoformat(),
        }, scope={"account": "junglestem"})])

    def _rename_repo(self, name):
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE facts_fact SET payload = %s
                   WHERE source_record = 'stemcell-agora' AND endpoint_id IN (
                       SELECT id FROM facts_endpoint
                       WHERE integration_key = 'github' AND dataset = 'repository'
                   )""",
                [Jsonb({
                    "name": name, "full_name": "junglestem/stemcell-agora",
                    "description": "Agora", "default_branch": "main", "private": False,
                })],
            )

    def test_schema_change_recompiles_the_ask_and_preserves_the_pin(self):
        self._stage_repo("stemcell-agora")
        source = integrations.get("github")
        repo = source.schema.entity("repository")
        old_repo = replace(repo, fields=tuple(f for f in repo.fields if f.name != "description"))
        old_schema = replace(source.schema, entities=tuple(
            old_repo if entity is repo else entity for entity in source.schema.entities
        ))
        body = {"question": "Show repos", "integration": "github"}
        old_board = self._github_board()
        with patch.dict(integrations._registered, {"github": replace(source, schema=old_schema)}):
            first, calls = self._post(body, old_board)
            original = self._plan(body)
            replay, calls = self._post(body, old_board, calls=calls)
            self.assertEqual(len(calls), 1)
            self.assertEqual(replay["lang"], first["lang"])
            self.assertEqual(replay["datasets"]["repos"]["rows"], first["datasets"]["repos"]["rows"])
            self.assertEqual(replay["interpretation"], first["interpretation"])
            self.assertEqual(self._plan(body).spec, original.spec)
            with ExitStack() as stack:
                for reader in self._staged_reads():
                    stack.enter_context(reader)
                response = self.client.post(
                    "/monitor/pinned-views/pins", {"answer": replay["feedback_token"]},
                    content_type="application/json", HTTP_HOST=HOST,
                )
                self.assertEqual(response.status_code, 201, response.content)
                pin = Pin.objects.get(pk=response.json()["pin"]["id"])
                original_pin = self.client.get(f"/monitor/pinned-views/pins/{pin.pk}", HTTP_HOST=HOST)
                self.assertEqual(original_pin.status_code, 200, original_pin.content)

        new_board = self._github_board()
        new_board["queries"][0]["select"].append("description")
        new_board["lang"] = new_board["lang"].replace('["name"]', '["name", "description"]')
        current, calls = self._post(body, new_board, calls=calls)
        self.assertEqual(len(calls), 2)
        self.assertEqual(current["datasets"]["repos"]["rows"], [
            {"name": "stemcell-agora", "description": "Agora"},
        ])
        refreshed = self._plan(body)
        self.assertEqual(refreshed.pk, original.pk)
        self.assertNotEqual(refreshed.schema_version, original.schema_version)

        with ExitStack() as stack:
            for reader in self._staged_reads():
                stack.enter_context(reader)
            composer = stack.enter_context(patch("apps.moab.composer_client.complete"))
            opened = self.client.get(f"/monitor/pinned-views/pins/{pin.pk}", HTTP_HOST=HOST)
        self.assertEqual(opened.status_code, 200, opened.content)
        self.assertEqual(opened.json()["datasets"]["repos"]["rows"], [{"name": "stemcell-agora"}])
        self.assertEqual(opened.json()["lang"], original_pin.json()["lang"])
        self.assertEqual(Pin.objects.get(pk=pin.pk).spec, pin.spec)
        composer.assert_not_called()

    def test_finance_follow_ups_use_the_requested_window(self):
        clock = datetime(2027, 1, 1, tzinfo=dt_timezone.utc)
        with patch.object(timezone, "now", return_value=clock):
            _stage("quickbooks", [
                _qbo_record("purchase", f"purchase:{month}", {
                    "TxnDate": f"2026-{month:02d}-15",
                    "CurrencyRef": {"value": "USD"},
                    "Line": [{"Amount": 10, "Description": "Office supplies"}] * count,
                }, {"account": "live"})
                for month, count in ((1, 700), (12, 17))
            ], {"account": ["live"]})

        def finances(question, first, last, *, previous=None, calls=None):
            body = {"question": question, "integration": "quickbooks"}
            if previous:
                body["steer"] = {"answer": previous["feedback_token"]}
            reply = {
                "queries": [{
                    "id": "profit", "entity": "profit_line", "select": ["date", "amount"],
                    "where": [
                        {"field": "date", "op": "gte", "value": first},
                        {"field": "date", "op": "lte", "value": last},
                    ],
                }],
                "lang": (
                    'root = Dashboard([section])\n'
                    'section = Section("Finances", [row])\n'
                    'row = Row([card])\n'
                    'card = Card("Profit lines", [table], "full")\n'
                    'table = Table("profit", [date, amount])\n'
                    'date = Column("date", "Date")\n'
                    'amount = Column("amount", "Amount")'
                ),
            }
            with patch.object(staged, "utcnow", return_value=clock):
                return self._post(body, reply, clock=clock, calls=calls)

        trailing, calls = finances("Show finances", "2026-11-01", "2026-12-31")
        year, _ = finances(
            "Show finances for year of 2026", "2026-01-01", "2026-12-31", previous=trailing, calls=calls,
        )
        december, _ = finances(
            "Show finances for December 2026", "2026-12-01", "2026-12-31", previous=year, calls=calls,
        )
        year_again, _ = finances(
            "Show finances for year of 2026", "2026-01-01", "2026-12-31", previous=december, calls=calls,
        )
        self.assertEqual(year["datasets"]["profit"]["total"], 717)
        self.assertEqual(december["datasets"]["profit"]["total"], 17)
        self.assertEqual(year_again["datasets"], year["datasets"])
        self.assertEqual(len(calls), 3)

    def test_unversioned_quickbooks_show_expenses_plan_recompiles(self):
        _stage("quickbooks", [
            _qbo_record("purchase", "purchase:expenses", {
                "CurrencyRef": {"value": "USD"},
                "Line": [{"Amount": 10, "Description": "Office supplies"}],
            }, {"account": "live"}),
        ], {"account": ["live"]})
        body = {"question": "Show expenses", "integrations": ["quickbooks"]}
        columns = ["document", "date", "account_type", "amount", "signed_amount", "currency"]

        def board(fields):
            return {
                "queries": [{"id": "expenses", "entity": "profit_line", "select": fields}],
                "lang": (
                    'root = Stack([title, expenses])\n'
                    'title = SectionTitle("Expenses")\n'
                    f'expenses = DataTable("Expenses", "expenses", {json.dumps(fields)})'
                ),
            }

        old = board(columns)
        legacy = QueryPlan.objects.create(
            owner_sub=str(self.owner.pk), key=query_snapshot.plan_key("Show expenses", ["quickbooks"]),
            spec={
                "keys": ["quickbooks"], "lang": old["lang"], "summary": "Expenses.",
                "queries": [Query("expenses", "profit_line", tuple(columns)).compiled()],
            },
        )
        self.assertEqual(legacy.schema_version, "")
        current, calls = self._post(body, board([*columns, "description"]))
        self.assertEqual(len(calls), 1, current)
        self.assertEqual(current["datasets"]["expenses"]["rows"][0]["description"], "Office supplies")
        updated = self._plan(body)
        self.assertEqual(updated.pk, legacy.pk)
        self.assertTrue(updated.schema_version)
        self.assertEqual(updated.spec["queries"][0]["select"], [*columns, "description"])

    def test_a_repeat_rereads_current_rows_without_calling_the_model(self):
        self._stage_repo("stemcell-agora")
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "github", "description": "Test integration"},
        ]))
        question = "Show the repositories"
        body = {"question": question, "integration": "github", "interaction": "board-572"}
        calls = []
        first, calls = self._post(body, self._github_board("compile 1"), calls=calls)
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["datasets"]["repos"]["rows"], [{"name": "stemcell-agora"}])
        self.assertNotIn("snapshot", first)
        self.assertFalse(first.get("from_cache"))

        self._rename_repo("renamed-agora")
        second, calls = self._post(body, self._github_board("compile 2"), calls=calls)
        self.assertEqual(len(calls), 1)
        self.assertEqual(second["datasets"]["repos"]["rows"], [{"name": "renamed-agora"}])
        self.assertTrue(second["from_cache"])
        self.assertEqual(second["lang"], first["lang"])
        self.assertEqual(second["interpretation"]["queries"], first["interpretation"]["queries"])
        self.assertEqual(second["interpretation"]["summary"], "compile 1")

        owner = str(self.owner.pk)
        self.assertEqual(query_history.read(owner, ["github"]), {"github": [question, question]})
        stored = self._plan(body).spec
        self.assertEqual(set(stored), {"keys", "queries", "lang", "summary"})
        self.assertNotIn("rows", json.dumps(stored))
        page = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        history = page.context["query_history"]
        self.assertEqual(history["github"], [question, question])
        self.assertNotIn("snapshot", json.dumps(history))
        self.assertFalse(Pin.objects.filter(owner_sub=owner).exists())
        self.assertFalse(any(pin["title"] == question for pin in page.context["pins"]))
        self.assertFalse(any(pin["title"] == question for pin in query_views.shelf(owner, self.owner)))

        context = self.client.post(
            CONTEXT, {"sources": ["github"]}, content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(context.status_code, 200, context.content)
        third, calls = self._post(body, self._github_board("compile 3"), calls=calls)
        self.assertEqual(len(calls), 1)
        self.assertEqual(third["datasets"]["repos"]["rows"], [{"name": "renamed-agora"}])
        self.assertEqual(third["lang"], first["lang"])

    def test_staged_list_limits_current_pointers_and_projects_selected_fields(self):
        _stage("github", [
            Record("repository", name, {"name": name, "description": "Unselected description",
                                        "updated_at": timezone.now().isoformat()},
                   scope={"account": "junglestem"})
            for name in ("charlie", "alpha", "bravo")
        ])
        board = self._github_board()
        board["queries"][0]["limit"] = 2
        reads = []

        def capture(execute, statement, params, many, context):
            result = execute(statement, params, many, context)
            if "chosen_domain" in str(statement):
                reads.append((str(statement), params, context["cursor"].rowcount))
            return result

        with connection.execute_wrapper(capture):
            body, _ = self._post({"question": "Show the repositories", "integration": "github"}, board)
        data = body["datasets"]["repos"]
        self.assertEqual(data["rows"], [{"name": "alpha"}, {"name": "bravo"}])
        self.assertEqual(data["total"], 3)
        self.assertTrue(data["truncated"])
        [(statement, params, count)] = reads
        self.assertEqual(count, 2)
        self.assertEqual(params[-1], 2)
        self.assertIn("jsonb_build_object", statement)
        self.assertNotIn("default_branch", statement)
        self.assertNotIn("description", statement)

    def test_a_failed_ask_is_not_replayed(self):
        body = {"question": "Show the repositories", "integration": "github"}
        calls = []
        refused = {"cannot_answer": "That is not in the GitHub data."}
        first, calls = self._post(body, refused, calls=calls)
        second, calls = self._post(body, refused, calls=calls)
        self.assertEqual(first["outcome"], "unsupported")
        self.assertEqual(second["outcome"], "unsupported")
        self.assertEqual(len(calls), 2)
        stored = QueryHistory.objects.get(owner_sub=str(self.owner.pk), source="github").questions
        self.assertTrue(all(isinstance(entry, str) for entry in stored))

    def test_websites_empty_replay_recovers_with_current_rows(self):
        now = timezone.now().replace(microsecond=0)
        sites = [
            {"slug": f"site-{i}", "name": f"Site {i}", "host": f"site{i}.example.com",
             "url": f"https://site{i}.example.com"}
            for i in range(7)
        ]
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_integration SET settings = %s WHERE integration_key = 'websites'",
                [Jsonb({"sites": sites})],
            )
        _stage("websites", [
            Record(dataset, sites[index % 7]["slug"], {
                "state": "up", "latency_ms": 40 + index % 7, "cert_days_left": 188,
                "levels": {level: "up" for level in websites.LEVELS},
            }, observed_at=now - timedelta(minutes=5 * (1 + index // 7)))
            for dataset in (*websites.LEVELS, "verdict")
            for index in range(3740)
        ])
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT e.dataset, count(*), count(*) FILTER (WHERE f.observed_at >= %s)
                   FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                   WHERE e.integration_key = 'websites' AND f.state = 'settled'
                   GROUP BY e.dataset""",
                [now - timedelta(minutes=30)],
            )
            self.assertCountEqual(
                cursor.fetchall(), [(dataset, 3740, 42) for dataset in (*websites.LEVELS, "verdict")],
            )
        parts = [
            ("status", "verdict", ["site", "state"], "site", "asc"),
            ("latency", "http_latency_history", ["site", "observed_at", "latency_ms"], "observed_at", "desc"),
            ("certs", "tls_status", ["site", "cert_days_left"], "cert_days_left", "asc"),
        ]
        board = {
            "interpretation": "Website status.",
            "queries": [
                {"id": ident, "entity": entity, "select": fields,
                 "order_by": [{"field": order, "direction": direction}], "limit": 42}
                for ident, entity, fields, order, direction in parts
            ],
            "lang": "root = Stack([status, latency, certs])\n" + "\n".join(
                f'{ident} = DataTable("{ident}", "{ident}", {json.dumps(fields)})'
                for ident, _, fields, _, _ in parts
            ),
        }
        body = {"question": "Show me status of websites", "integration": "websites"}
        owner = str(self.owner.pk)
        for assisted in (False, True):
            with self.subTest(smart_board=assisted):
                UserPreference.objects.update_or_create(
                    user_sub=owner, defaults={"values": {"smart_board": assisted}},
                )
                self.assertEqual(smart_board.generation_policy(self.owner) is not None, assisted)
                history_reads = []

                def capture(execute, statement, params, many, context):
                    result = execute(statement, params, many, context)
                    if "WITH observations AS MATERIALIZED" in str(statement):
                        history_reads.append((str(statement), params, context["cursor"].rowcount))
                    return result

                with connection.execute_wrapper(capture):
                    fresh, _ = self._post(body, board, clock=now)
                [(statement, params, count)] = history_reads
                self.assertEqual((params[-1], count), (42, 42))
                self.assertNotIn("payload", statement.split("), latest AS")[0])
                self.assertIn("jsonb_build_array", statement)
                self.assertNotIn("responses", statement)
                self.assertEqual(fresh["datasets"]["latency"]["total"], 3740)
                self.assertTrue(fresh["datasets"]["latency"]["truncated"])
                self.assertEqual(fresh["outcome"], "matched", fresh.get("refusal_text"))
                self.assertEqual(
                    {key: len(data["rows"]) for key, data in fresh["datasets"].items()},
                    {"status": 7, "latency": 42, "certs": 7},
                )
                self.assertEqual(
                    fresh["datasets"]["status"]["rows"],
                    [{"site": site["name"], "state": "up"} for site in sites],
                )
                self.assertEqual(
                    {(row["site"], row["latency_ms"]) for row in fresh["datasets"]["latency"]["rows"]},
                    {(site["name"], 40 + index) for index, site in enumerate(sites)},
                )
                self.assertEqual({row["cert_days_left"] for row in fresh["datasets"]["certs"]["rows"]}, {188})
                # A legacy plan with a still-valid predicate that matches no current sites.
                plan = self._plan(body)
                for query in plan.spec["queries"]:
                    query["where"] = [{"field": "site", "op": "eq", "value": "Retired site"}]
                plan.save(update_fields=["spec"])
                repaired, calls = self._post(body, board, clock=now)
                self.assertEqual(repaired["outcome"], "matched", repaired.get("provenance"))
                self.assertNotIn("from cache", repaired.get("provenance", ""))
                self.assertEqual(repaired["datasets"], fresh["datasets"])
                hit, calls = self._post(body, board, clock=now, calls=calls)
                self.assertEqual(len(calls), 1)
                self.assertIn("from cache", hit["provenance"])
                self.assertEqual(hit["datasets"], fresh["datasets"])
                with ExitStack() as stack:
                    for reader in self._staged_reads():
                        stack.enter_context(reader)
                    pinned = self.client.post(
                        "/monitor/pinned-views/pins", {"answer": hit["feedback_token"]},
                        content_type="application/json", HTTP_HOST=HOST,
                    )
                    self.assertIn(pinned.status_code, (200, 201), pinned.content)
                    pin_id = pinned.json()["pin"]["id"]
                    opened = self.client.get(f"/monitor/pinned-views/pins/{pin_id}", HTTP_HOST=HOST)
                self.assertEqual(opened.status_code, 200, opened.content)
                self.assertEqual(
                    {key: data["rows"] for key, data in opened.json()["datasets"].items()},
                    {key: data["rows"] for key, data in fresh["datasets"].items()},
                )

    def test_github_zero_row_answer_is_not_cached(self):
        body = {"question": "Show the repositories", "integration": "github"}
        self._stage_repo("stemcell-agora")
        empty = self._github_board()
        empty["queries"][0]["where"] = [{"field": "name", "op": "eq", "value": "retired-repo"}]
        first, calls = self._post(body, empty)
        self.assertEqual(first["outcome"], "zero")
        self.assertEqual(QueryHistory.objects.get(owner_sub=str(self.owner.pk), source="github").questions,
                         [body["question"]])
        second, calls = self._post(body, self._github_board(), calls=calls)
        self.assertEqual(second["outcome"], "matched")
        self.assertEqual(len(calls), 2)

    def test_an_amendment_compiles_again_and_leaves_the_plain_snapshot(self):
        self._stage_repo("stemcell-agora")
        body = {"question": "Show the repositories", "integration": "github"}
        calls = []
        first, calls = self._post(body, self._github_board("compile 1"), calls=calls)
        amended = {
            "interpretation": "Repositories, amended.",
            "queries": [{"id": "repos", "entity": "repository", "select": ["name"]}],
            "lang": (
                'root = Stack([title, repos])\n'
                'title = SectionTitle("Repositories amended")\n'
                'repos = DataTable("Repositories", "repos", ["name"])'
            ),
        }
        changed, calls = self._post(
            {**body, "amendment": "Rename the title.", "previous": first["lang"]}, amended, calls=calls,
        )
        self.assertEqual(len(calls), 2, changed)
        self.assertIn("Repositories amended", changed["lang"])
        replayed, calls = self._post(body, self._github_board("compile 3"), calls=calls)
        self.assertEqual(len(calls), 2)
        self.assertEqual(replayed["lang"], first["lang"])
        self.assertNotIn("amended", replayed["lang"])

    def test_config_registry_and_policy_changes_keep_the_plan(self):
        self._stage_repo("stemcell-agora")
        body = {"question": "Show the repositories", "integration": "github"}
        board = self._github_board("original")
        first, calls = self._post(body, board)
        self.assertEqual(len(calls), 1, first)
        original = self._plan(body).spec

        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE collector_integration
                   SET settings = settings || %s::jsonb
                   WHERE integration_key = 'github'""",
                [json.dumps({"snapshot_probe": "1"})],
            )
        retuned, calls = self._post(body, board, calls=calls)
        self.assertIn("from cache", retuned["provenance"])

        registry = descriptors.load()
        with patch.object(descriptors, "load", return_value={**registry, "version": registry["version"] + 1}):
            rebuilt, calls = self._post(body, board, calls=calls)
        self.assertIn("from cache", rebuilt["provenance"])

        saved = self.client.post(
            POLICY, {"text": "Prefer a short table.", "department": "operations"}, HTTP_HOST=HOST,
        )
        self.assertLess(saved.status_code, 400, saved.content)
        self.assertGreater(
            tenancy.setting_versions(self.world.acme, tenancy.SMART_BOARD_POLICY).first().version, 1,
        )
        revised, calls = self._post(body, board, calls=calls)
        self.assertIn("from cache", revised["provenance"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(self._plan(body).spec, original)
        self.assertEqual(QueryPlan.objects.count(), 1)

    def test_an_invalid_query_is_recompiled_once_and_replaces_the_plan(self):
        self._stage_repo("stemcell-agora")
        body = {"question": "Show the repositories", "integration": "github"}
        first, calls = self._post(body, self._github_board("original"))
        self.assertEqual(first["outcome"], "matched", first)
        plan = self._plan(body)
        # Simulate a plan compiled against a schema that exposed a field since removed.
        plan.spec["queries"][0]["select"] = ["removed_field"]
        plan.save(update_fields=["spec"])

        replacement, calls = self._post(body, self._github_board("replacement"), calls=calls)
        self.assertEqual(replacement["outcome"], "matched", replacement)
        self.assertEqual(len(calls), 2)
        plan.refresh_from_db()
        self.assertEqual(plan.spec["summary"], "replacement")
        self.assertNotIn("removed_field", json.dumps(plan.spec))
        hit, calls = self._post(body, self._github_board("unexpected"), calls=calls)
        self.assertEqual(len(calls), 2)
        self.assertIn("from cache", hit["provenance"])
        self.assertEqual(hit["datasets"]["repos"]["rows"], replacement["datasets"]["repos"]["rows"])

    def test_a_multi_source_snapshot_replays_every_selected_integration(self):
        _stage("websites", [Record("http", "junglestem-com", {
            "state": "up", "latency_ms": 40, "detail": "status 200", "status_code": 200,
        })])
        _stage("godaddy", [Record("domain", "example.com", {
            "domain": "example.com", "status": "ACTIVE", "expires": "2030-01-01", "renewAuto": True,
        })])
        board = {
            "interpretation": "Websites and domains.",
            "queries": [
                {"id": "sites", "integration": "websites", "entity": "http_status", "select": ["site", "state"]},
                {"id": "domains", "integration": "godaddy", "entity": "domain", "select": ["domain", "status"]},
            ],
            "lang": (
                'root = Stack([title, sites, domains])\n'
                'title = SectionTitle("Sources")\n'
                'sites = DataTable("Sites", "sites", ["site", "state"])\n'
                'domains = DataTable("Domains", "domains", ["domain", "status"])'
            ),
        }
        question = "Show websites and domains"
        body = {"question": question, "integrations": ["websites", "godaddy"]}
        calls = []
        with patch.object(query_views, "perf_counter", side_effect=[10, 14.5]):
            first, calls = self._post(body, board, calls=calls)
        self.assertEqual(first["provenance"], "served in 4.5s by test/model")
        self.assertEqual(first["served_model"], "test/model")
        self.assertFalse(first["pin"]["pinnable"])
        self.assertEqual(len(calls), 1, first)
        self.assertEqual(first["outcome"], "matched", first)
        self.assertEqual(first["datasets"]["sites"]["rows"], [{"site": "junglestem.com", "state": "up"}])
        self.assertEqual(first["datasets"]["domains"]["rows"], [{"domain": "example.com", "status": "ACTIVE"}])
        with patch.object(query_views, "perf_counter", side_effect=[20, 20.2]):
            second, calls = self._post(
                {"question": question, "integrations": ["godaddy", "websites"]}, board, calls=calls,
            )
        self.assertEqual(second["provenance"], "served in 0.2s from cache")
        self.assertIsNone(second["served_model"])
        self.assertEqual(second["pin"], {"pinnable": True, "id": None})
        self.assertEqual(len(calls), 1)
        self.assertEqual(second["datasets"]["sites"]["rows"], first["datasets"]["sites"]["rows"])
        self.assertEqual(second["datasets"]["domains"]["rows"], first["datasets"]["domains"]["rows"])
        self.assertEqual(second["interpretation"]["queries"], first["interpretation"]["queries"])
        self.assertEqual(second["lang"], first["lang"])
        stored = self._plan(body).spec
        self.assertEqual(stored["keys"], ["websites", "godaddy"])
        self.assertEqual(
            {query["integration"] for query in stored["queries"]}, {"websites", "godaddy"},
        )

        with ExitStack() as stack:
            for reader in self._staged_reads():
                stack.enter_context(reader)
            response = self.client.post(
                "/monitor/pinned-views/pins", {"answer": second["feedback_token"]},
                content_type="application/json", HTTP_HOST=HOST,
            )
            self.assertEqual(response.status_code, 201)
            pin = Pin.objects.get(pk=response.json()["pin"]["id"])
            opened = self.client.get(f"/monitor/pinned-views/pins/{pin.pk}", HTTP_HOST=HOST)
            self.assertEqual(opened.status_code, 200)
            self.assertEqual(opened.json()["datasets"]["sites"]["rows"], second["datasets"]["sites"]["rows"])
            self.assertEqual(opened.json()["datasets"]["domains"]["rows"], second["datasets"]["domains"]["rows"])
        self.assertEqual(pin.sources, stored["keys"])
        self.assertEqual(pin.spec["queries"], stored["queries"])
        self.assertNotIn("datasets", pin.spec)
        third, calls = self._post(
            {"question": question, "integrations": ["websites", "godaddy"]}, board, calls=calls,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(third["pin"], {"pinnable": True, "id": pin.pk})

    def test_one_viewers_snapshot_does_not_serve_another(self):
        self._stage_repo("stemcell-agora")
        question = "Show the repositories"
        body = {"question": question, "integration": "github"}
        calls = []
        first, calls = self._post(body, self._github_board("owner compile"), calls=calls)
        self.assertEqual(len(calls), 1)
        assign_integration_department(
            actor=self.owner, tenant=self.world.acme, integration_key="github", code="operations",
        )
        still, calls = self._post(body, self._github_board("owner compile again"), calls=calls)
        self.assertEqual(len(calls), 1)
        self.assertEqual(still["interpretation"]["summary"], "owner compile")

        reader = member(
            self.owner, self.world.acme, "snapshot-reader@acme.example",
            (self.world.acme_root, "department.operations.view"),
        )
        self.client.force_login(reader)
        theirs, calls = self._post(body, self._github_board("reader compile"), calls=calls)
        self.assertEqual(len(calls), 2)
        self.assertEqual(theirs["interpretation"]["summary"], "reader compile")
        self.assertEqual(theirs["datasets"]["repos"]["rows"], [{"name": "stemcell-agora"}])
        self.client.force_login(self.owner)
        owner_again, calls = self._post(body, self._github_board("owner compile later"), calls=calls)
        self.assertEqual(len(calls), 2)
        self.assertEqual(owner_again["interpretation"]["summary"], "owner compile")
        owner_sub = str(self.owner.pk)
        reader_sub = str(reader.pk)
        self.assertEqual(
            self._plan(body, owner_sub).spec["summary"],
            "owner compile",
        )
        self.assertEqual(
            self._plan(body, reader_sub).spec["summary"],
            "reader compile",
        )

    def test_history_applies_filters_and_stable_order_before_its_limit(self):
        now = timezone.now()
        slug = websites.site_table.SITES[0].slug
        _stage("websites", [
            Record("http", slug, {"latency_ms": latency, "state": state,
                                  "responses": [{"body": "unselected"}]},
                   observed_at=now - timedelta(seconds=offset))
            for offset, latency, state in ((1, 99, "down"), (2, 50, "up"), (3, 50, "up"),
                                           (4, 25, "up"), (5, None, "up"))
        ])
        board = {
            "interpretation": "Slowest healthy probes.",
            "queries": [{
                "id": "probes", "entity": "http_latency_history", "select": ["observed_at"],
                "where": [{"field": "state", "op": "eq", "value": "up"},
                          {"field": "latency_ms", "op": "gte", "value": 25}],
                "order_by": [{"field": "latency_ms", "direction": "desc"}], "limit": 2,
            }],
            "lang": 'root = Stack([probes])\nprobes = DataTable("Probes", "probes", ["observed_at"])',
        }
        body, _ = self._post({"question": "Show slow healthy probes", "integration": "websites"}, board, clock=now)
        data = body["datasets"]["probes"]
        self.assertEqual(data["rows"], [
            {"observed_at": (now - timedelta(seconds=offset)).isoformat()} for offset in (3, 2)
        ])
        self.assertEqual(data["total"], 3)
        self.assertTrue(data["truncated"])
        self.assertEqual(data["source"]["observed_at"], (now - timedelta(seconds=1)).isoformat())

    def test_a_clock_relative_question_rereads_the_current_window_from_the_same_structure(self):
        opened = timezone.now().replace(microsecond=0)
        later = opened + timedelta(days=10)
        _stage("websites", [Record("http", "junglestem-com", {
            "latency_ms": 11, "state": "up",
        }, observed_at=opened)])
        board = {
            "interpretation": "Ping time over the last 7 days.",
            "queries": [{
                "id": "pings", "entity": "http_latency_history",
                "select": ["site", "observed_at", "latency_ms", "state"],
            }],
            "lang": (
                'root = Stack([title, pings])\n'
                'title = SectionTitle("Ping time")\n'
                'pings = DataTable("Ping time", "pings", ["site", "observed_at", "latency_ms", "state"])'
            ),
        }
        body = {"question": "Ping time over the last 7 days", "integration": "websites"}
        calls = []
        first, calls = self._post(body, board, clock=opened, calls=calls)
        self.assertEqual(len(calls), 1, first)
        self.assertEqual(first["outcome"], "matched", first)
        self.assertEqual(
            [row["latency_ms"] for row in first["datasets"]["pings"]["rows"]], [11],
        )
        self.assertEqual(first["interpretation"]["queries"][0]["where"], [])
        _stage("websites", [Record("http", "junglestem-com", {
            "latency_ms": 22, "state": "up",
        }, observed_at=later)])
        second, calls = self._post(body, board, clock=later, calls=calls)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            [row["latency_ms"] for row in second["datasets"]["pings"]["rows"]], [22],
        )
        self.assertEqual(second["lang"], first["lang"])
        self.assertEqual(second["interpretation"]["queries"], first["interpretation"]["queries"])
        stored = self._plan(body).spec
        self.assertEqual(stored["queries"], first["interpretation"]["queries"])
        self.assertEqual(stored["lang"], first["lang"])

    def test_a_plan_survives_history_eviction(self):
        self._stage_repo("stemcell-agora")
        question = "Show the oldest repositories"
        body = {"question": question, "integration": "github"}
        first, calls = self._post(body, self._github_board("original"))
        self.assertEqual(first["outcome"], "matched", first)
        for index in range(query_history.LIMIT + 1):
            filler = {**body, "question": f"Show repository list {index}"}
            result, calls = self._post(filler, self._github_board("filler"), calls=calls)
            self.assertEqual(result["outcome"], "matched", result)
        owner = str(self.owner.pk)
        history = query_history.read(owner, ["github"])["github"]
        self.assertEqual(len(history), query_history.LIMIT)
        self.assertNotIn(question, history)
        self.assertEqual(QueryPlan.objects.filter(owner_sub=owner).count(), query_history.LIMIT + 2)

        second, calls = self._post(body, self._github_board("unexpected"), calls=calls)
        self.assertEqual(len(calls), query_history.LIMIT + 2)
        self.assertIn("from cache", second["provenance"])
        self.assertEqual(second["datasets"]["repos"]["rows"], first["datasets"]["repos"]["rows"])

    def test_a_relative_date_bound_moves_on_a_later_day_without_calling_the_model(self):
        opened = datetime(2026, 12, 1, tzinfo=dt_timezone.utc)
        later = datetime(2026, 12, 11, tzinfo=dt_timezone.utc)
        document = upload(str(self.owner.pk), "orders.csv", (
            "name,placed\n"
            "early,2026-11-20\n"
            "near,2026-11-25\n"
            "fresh,2026-12-08\n"
        ).encode())
        compiled_start = (opened.date() - timedelta(days=7)).isoformat()
        compiled_end = opened.date().isoformat()
        moved_start = (later.date() - timedelta(days=7)).isoformat()
        moved_end = later.date().isoformat()
        board = {
            "interpretation": "Orders in the last 7 days.",
            "queries": [{
                "id": "orders", "entity": "data", "select": ["name", "placed"],
                "where": [
                    {"field": "placed", "op": "gte", "value": compiled_start},
                    {"field": "placed", "op": "lte", "value": compiled_end},
                ],
            }],
            "lang": (
                'root = Stack([title, orders])\n'
                'title = SectionTitle("Orders")\n'
                'orders = DataTable("Orders", "orders", ["name", "placed"])'
            ),
        }
        question = "Orders in the last 7 days"
        body = {"question": question, "integration": f"doc-{document.pk}"}
        calls = []
        first, calls = self._post(body, board, clock=opened, calls=calls)
        self.assertEqual(len(calls), 1, first)
        self.assertEqual(first["outcome"], "matched", first)
        self.assertEqual([row["name"] for row in first["datasets"]["orders"]["rows"]], ["near"])
        self.assertEqual(
            [item["value"] for item in first["interpretation"]["queries"][0]["where"]],
            [compiled_start, compiled_end],
        )
        stored = self._plan(body).spec
        self.assertEqual(
            [item["value"] for item in stored["queries"][0]["where"]],
            [{"days_before_today": 7}, {"days_before_today": 0}],
        )
        self.assertNotIn(compiled_start, json.dumps(stored))

        second, calls = self._post(body, board, clock=later, calls=calls)
        self.assertEqual(len(calls), 1, second)
        self.assertEqual([row["name"] for row in second["datasets"]["orders"]["rows"]], ["fresh"])
        self.assertEqual(
            [item["value"] for item in second["interpretation"]["queries"][0]["where"]],
            [moved_start, moved_end],
        )
        self.assertEqual(second["lang"], first["lang"])
        replayed = self._plan(body).spec
        self.assertEqual(
            [item["value"] for item in replayed["queries"][0]["where"]],
            [{"days_before_today": 7}, {"days_before_today": 0}],
        )
        self.assertNotIn(moved_start, json.dumps(replayed))

    def test_a_mixed_window_keeps_the_named_day_and_moves_only_the_relative_end(self):
        self._assert_mixed_named_day("Orders placed between 2026-12-25 and today")

    def test_a_mixed_window_keeps_a_month_name_day_and_moves_only_the_relative_end(self):
        # "December 25, 2026" is the same fixed day as 2026-12-25. Replay must not
        # slide that end forward and drop the Dec 26 row.
        self._assert_mixed_named_day("Orders placed between December 25, 2026 and today")

    def test_a_mixed_window_keeps_a_us_numeric_day_and_moves_only_the_relative_end(self):
        # "12/25/2026" is the same fixed day as 2026-12-25. Replay must not slide
        # that end forward and drop the Dec 26 row.
        self._assert_mixed_named_day("Orders placed between 12/25/2026 and today")

    def test_a_us_numeric_day_stays_literal_when_the_composer_encoded_the_relative_end(self):
        # The composer already wrote today as days before today and left 12/25/2026
        # as 2026-12-25. Replay on Jan 1 must still keep the Dec 26 row, with no
        # second model call.
        self._assert_mixed_named_day(
            "Orders placed between 12/25/2026 and today",
            relative_end={"days_before_today": 0},
        )

    def _assert_mixed_named_day(self, question, *, relative_end=None):
        opened = datetime(2026, 12, 27, tzinfo=dt_timezone.utc)
        later = datetime(2027, 1, 1, tzinfo=dt_timezone.utc)
        named = "2026-12-25"
        document = upload(str(self.owner.pk), "orders.csv", (
            "name,placed\n"
            "before,2026-12-24\n"
            "named,2026-12-25\n"
            "kept,2026-12-26\n"
            "opened,2026-12-27\n"
            "between,2026-12-30\n"
            "replay,2027-01-01\n"
        ).encode())
        end = opened.date().isoformat() if relative_end is None else relative_end
        board = {
            "interpretation": question + ".",
            "queries": [{
                "id": "orders", "entity": "data", "select": ["name", "placed"],
                "where": [
                    {"field": "placed", "op": "gte", "value": named},
                    {"field": "placed", "op": "lte", "value": end},
                ],
            }],
            "lang": (
                'root = Stack([title, orders])\n'
                'title = SectionTitle("Orders")\n'
                'orders = DataTable("Orders", "orders", ["name", "placed"])'
            ),
        }
        body = {"question": question, "integration": f"doc-{document.pk}"}
        calls = []
        first, calls = self._post(body, board, clock=opened, calls=calls)
        self.assertEqual(len(calls), 1, first)
        self.assertEqual(first["outcome"], "matched", first)
        self.assertEqual(
            [row["name"] for row in first["datasets"]["orders"]["rows"]],
            ["named", "kept", "opened"],
        )
        self.assertEqual(
            [item["value"] for item in first["interpretation"]["queries"][0]["where"]],
            [named, opened.date().isoformat()],
        )
        stored = self._plan(body).spec
        self.assertEqual(
            [item["value"] for item in stored["queries"][0]["where"]],
            [named, {"days_before_today": 0}],
        )

        second, calls = self._post(body, board, clock=later, calls=calls)
        self.assertEqual(len(calls), 1, second)
        self.assertEqual(
            [row["name"] for row in second["datasets"]["orders"]["rows"]],
            ["named", "kept", "opened", "between", "replay"],
        )
        self.assertEqual(
            [item["value"] for item in second["interpretation"]["queries"][0]["where"]],
            [named, later.date().isoformat()],
        )
        self.assertEqual(second["lang"], first["lang"])
        replayed = self._plan(body).spec
        self.assertEqual(
            [item["value"] for item in replayed["queries"][0]["where"]],
            [named, {"days_before_today": 0}],
        )
