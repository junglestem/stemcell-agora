"""Ask reads distinguish an unsupported question, an unavailable source, and a true zero (#158)."""
import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core import signing
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from psycopg.types.json import Jsonb

from apps.commondata.collector.pollers import REGISTRY, unifi_home
from apps.commondata.collector.stage import Record, stage_records
from apps.moab import document_views, integrations
from apps.moab.composer_client import Completion
from apps.moab.integrations.generation import Generation, payload
from apps.moab.documents.services import upload
from apps.moab.query_views import SALT
from apps.moab.read_models import staged
from apps.moab.scope import Scope
from config.testkit import PASSWORD, World, member

HOST = "agora.junglestem.jstem.io"
ROOT = Path(__file__).resolve().parents[3]


def _finish(key, outcome="settled", *, age=None, error_class=None):
    finished = timezone.now() if age is None else timezone.now() - age
    with connection.cursor() as cursor:
        cursor.execute("""
            INSERT INTO collector_run (integration_key, started_at, finished_at, outcome, error_class)
            VALUES (%s, %s, %s, %s, %s)
        """, (key, finished, finished, outcome, error_class))


def _stage(key, records, target_scope=None):
    with connection.cursor() as cursor:
        if target_scope is not None:
            cursor.execute(
                "UPDATE collector_integration SET target_scope = %s WHERE integration_key = %s",
                [Jsonb(target_scope), key],
            )
        cursor.execute("""
            SELECT org_node_id, rbac_domain, public, target_scope
            FROM collector_integration WHERE integration_key = %s
        """, [key])
        node, domain, public, scope = cursor.fetchone()
        if isinstance(scope, str):
            scope = json.loads(scope)
        stage_records(cursor, {
            "key": key, "org_node_id": node, "rbac_domain": domain, "public": public,
            "target_scope": scope or {}, "secrets": [],
        }, records, timezone.now())


@override_settings(ALLOWED_HOSTS=[HOST], COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
class AskReadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())

    def setUp(self):
        self.client.force_login(self.owner)

    def _patched(self):
        return (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )

    def _read(self, key, entity):
        with self._patched()[0], self._patched()[1], self._patched()[2]:
            scope = document_views.scope_for(self.owner)
            return integrations.get(key).read(entity, scope)

    def _ask(self, question, key, reply, *, complete=None):
        with self._patched()[0], self._patched()[1], self._patched()[2], patch(
            "apps.moab.composer_client.complete", side_effect=complete,
            return_value=Completion(json.dumps(reply), "test/model", 0, 0, 0, None),
        ):
            return self.client.post(
                "/monitor/analytics/ask/query",
                {"question": question, "integration": key, "interaction": "board-158"},
                content_type="application/json", HTTP_HOST=HOST,
            )

    def test_github_repository_rows_come_back_when_the_account_is_in_scope(self):
        _stage("github", [Record("repository", "stemcell-agora", {
            "name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
            "description": "Agora", "default_branch": "main", "private": False,
            "owner": {"login": "junglestem"},
        }, scope={"account": "junglestem"})])
        result = self._read("github", "repository")
        self.assertEqual(result.rows, [{
            "source_record": "stemcell-agora", "name": "stemcell-agora",
            "full_name": "junglestem/stemcell-agora", "description": "Agora",
            "default_branch": "main", "private": False,
        }])
        self.assertEqual(result.source["outcome"], "matched")
        self.assertEqual(result.source["ref"], "github.repository")

    def test_unifi_and_proxmox_rows_come_back(self):
        _stage("unifi_home", [Record("device", "hall", {
            "id": "ap", "name": "Hall", "model": "U6", "state": "ONLINE",
        }, scope={"site": "default"})], {"site": ["default"]})
        _stage("proxmox", [Record("cluster_status", "0:pve", {"name": "pve", "type": "node", "online": 1})])
        unifi = self._read("unifi_home", "device")
        proxmox = self._read("proxmox", "cluster_member")
        self.assertEqual(unifi.rows[0]["state"], "online")
        self.assertEqual(unifi.source["outcome"], "matched")
        self.assertEqual(proxmox.rows[0]["name"], "pve")
        self.assertEqual(proxmox.source["outcome"], "matched")

    def test_every_collector_integration_has_an_analytics_schema(self):
        for key in REGISTRY:
            with self.subTest(key=key):
                self.assertTrue(integrations.get(key).schema.entities)

    def test_every_unifi_dataset_is_bound_in_the_composer_schema(self):
        classic = {
            path.removeprefix("/api/s/{site}/").removeprefix("/api/").replace("/", "_")
            for path in unifi_home.CLASSIC_SURFACE + unifi_home.UNSTAGED_READS
        }
        expected = classic | {"site", "device", "client", "device_detail", "device_statistics"}
        surface = staged.SURFACES["unifi_home"]
        entities = integrations.get("unifi_home").schema.describe()["entities"]
        self.assertEqual({surface[entity["name"]][0] for entity in entities}, expected)

    def test_unifi_fresh_ask_binds_health_devices_and_alarms_in_both_modes(self):
        records = [
            ("stat_health", {"subsystem": "wlan", "status": "ok", "num_ap": 1}),
            ("device", {"_id": "ap", "name": "Hall", "state": 1}),
            ("list_alarm", {"_id": "alarm", "msg": "Access point restarted", "archived": False}),
        ]
        _stage("unifi_home", [
            Record(dataset, "default:one", data, scope={"site": "default"})
            for dataset, data in records
        ], {"site": ["default"]})
        response = self.client.post(
            "/monitor/analytics/smart-board-policy", {"text": "Prefer a concise overview."}, HTTP_HOST=HOST,
        )
        self.assertLess(response.status_code, 400)
        reply = {
            "interpretation": "UniFi site health, devices, and alarms.",
            "queries": [
                {"id": "health", "entity": "site_health", "select": ["subsystem", "status", "access_points"]},
                {"id": "devices", "entity": "device", "select": ["id", "name", "state"]},
                {"id": "alarms", "entity": "alarm", "select": ["message", "archived"]},
            ],
            "lang": (
                'root = Stack([t, h, d, a])\n'
                't = SectionTitle("UniFi Home")\n'
                'h = DataTable("Site health", "health", ["subsystem", "status", "access_points"])\n'
                'd = DataTable("Devices", "devices", ["id", "name", "state"])\n'
                'a = DataTable("Alarms", "alarms", ["message", "archived"])'
            ),
        }
        expected = {
            "health": [{"subsystem": "wlan", "status": "ok", "access_points": 1}],
            "devices": [{"id": "ap", "name": "Hall", "state": "online"}],
            "alarms": [{"message": "Access point restarted", "archived": False}],
        }
        question = "Show UniFi site health, devices, and alarms"
        for enabled in (False, True):
            with self.subTest(smart_board=enabled):
                preference = self.client.post(
                    "/settings/moab/preferences", {"values": {"smart_board": enabled}},
                    content_type="application/json", HTTP_HOST=HOST,
                )
                self.assertEqual(preference.status_code, 200)

                def complete(messages):
                    system, user = messages
                    self.assertEqual(user["content"], question)
                    self.assertIn(
                        "Prefer a concise overview." if enabled else "Follow the user's query literally",
                        system["content"],
                    )
                    for query in reply["queries"]:
                        self.assertIn(f'"name": "{query["entity"]}"', system["content"])
                    return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

                # Clear drops the steer binding. Replay the initial request shape.
                answers = [
                    self._ask(question, "unifi_home", reply, complete=complete).json()
                    for _ in range(2)
                ]
                for answer in answers:
                    self.assertEqual(answer["outcome"], "matched", answer)
                    self.assertEqual({
                        key: dataset["rows"] for key, dataset in answer["datasets"].items()
                    }, expected)
                self.assertEqual(answers[0]["lang"], answers[1]["lang"])

    def test_home_assistant_ask_reads_staged_entity_states(self):
        _stage("homeassistant", [Record("state", "binary_sensor.hall", {
            "entity_id": "binary_sensor.hall", "state": "on",
            "attributes": {"friendly_name": "Hall motion"},
        })])
        response = self._ask("Please show home assistant data", "homeassistant", {
            "interpretation": "Home Assistant entity states.",
            "queries": [{"id": "states", "entity": "state", "select": ["name", "state"]}],
            "lang": 'root = Stack([d])\nd = DataTable("States", "states", ["name", "state"])',
        })
        self.assertEqual(response.status_code, 200)
        dataset = response.json()["datasets"]["states"]
        self.assertEqual(dataset["source"]["ref"], "homeassistant.state")
        self.assertEqual(dataset["source"]["outcome"], "matched")

    def test_scope_read_failure_names_each_selected_integration(self):
        for key, name in (("homeassistant", "Home Assistant"), ("unifi_home", "UniFi Home"),
                          ("github", "GitHub")):
            with self.subTest(key=key), patch("apps.moab.query_views.scope_for", side_effect=RuntimeError):
                response = self._ask("Show online devices", key, {})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["outcome"], "unavailable")
                self.assertIn(name, response.json()["error"])

    def test_a_stored_domain_the_usual_label_misses_is_still_read(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('github', 'repository', %s, 'financial', 'source', false)
                RETURNING id
            """, [self.world.acme_root.pk])
            endpoint = cursor.fetchone()[0]
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, 'stemcell-agora', %s, 'settled', %s)
            """, [endpoint, timezone.now(), Jsonb({"name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
                                                    "description": "Agora", "default_branch": "main", "private": False})])
        result = self._read("github", "repository")
        self.assertEqual(result.rows[0]["name"], "stemcell-agora")
        self.assertEqual(result.source["outcome"], "matched")

    def test_github_settled_with_no_account_scope_is_unavailable(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET target_scope = '{}'::jsonb WHERE integration_key = 'github'")
            cursor.execute("UPDATE facts_endpoint SET latest_settled_fact_id = NULL WHERE integration_key = 'github'")
            cursor.execute("""
                DELETE FROM facts_fact WHERE endpoint_id IN (
                    SELECT id FROM facts_endpoint WHERE integration_key = 'github'
                )
            """)
        _finish("github")
        result = self._read("github", "repository")
        self.assertEqual(result.rows, [])
        self.assertIsNotNone(result.source)
        self.assertEqual(result.source["outcome"], "unavailable")
        self.assertIn("account", result.source["error"])
        self.assertNotIn("no data yet", result.source["error"])

    def test_unifi_read_error_is_a_caused_unavailable_answer(self):
        reply = {
            "interpretation": "Devices on the home network.",
            "queries": [{"id": "devices", "entity": "device", "select": ["name", "state"]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Network")\nd = DataTable("Devices", "devices", ["name", "state"])',
        }
        with (
            patch("apps.commondata.services.moab_staged_facts", side_effect=RuntimeError("secret payload")),
            self.assertLogs("apps.moab.read_models.staged", level="ERROR") as logs,
        ):
            response = self._ask("Show network status", "unifi_home", reply)
        self.assertIn("staged read failed for unifi_home.device", logs.output[0])
        self.assertIn("RuntimeError: secret payload", logs.output[0])
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["outcome"], "unavailable")
        source = body["datasets"]["devices"]["source"]
        self.assertEqual(source["outcome"], "unavailable")
        self.assertIn("RuntimeError", source["error"])
        self.assertNotIn("secret payload", source["error"])
        self.assertNotEqual(body.get("error"), "The request failed.")

    def test_cannot_answer_is_unsupported_and_a_filtered_read_is_a_true_zero(self):
        refused = self._ask("Show repositories", "github", {"cannot_answer": "That is not in the GitHub data."})
        self.assertEqual(refused.status_code, 200)
        self.assertEqual(refused.json()["outcome"], "unsupported")
        self.assertIn("not in the GitHub data", refused.json()["refusal_text"])

        _stage("github", [Record("repository", "stemcell-agora", {
            "name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
            "description": "Agora", "default_branch": "main", "private": False,
            "owner": {"login": "junglestem"},
        }, scope={"account": "junglestem"})])
        reply = {
            "interpretation": "Repositories named no-such-repo.",
            "queries": [{"id": "repos", "entity": "repository", "select": ["name"],
                         "where": [{"field": "name", "op": "eq", "value": "no-such-repo"}]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Repositories")\nd = DataTable("Repositories", "repos", ["name"])',
        }
        response = self._ask("Show repositories", "github", reply)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["outcome"], "zero")
        dataset = body["datasets"]["repos"]
        self.assertEqual(dataset["rows"], [])
        self.assertEqual(dataset["source"]["state"], "settled")
        self.assertNotEqual(dataset["source"]["outcome"], "unavailable")

    def test_an_unscoped_settled_collection_with_no_rows_is_a_true_zero_until_it_is_stale(self):
        _finish("proxmox")
        fresh = self._read("proxmox", "cluster_member")
        self.assertEqual(fresh.rows, [])
        self.assertEqual(fresh.source["outcome"], "zero")
        self.assertEqual(fresh.source["state"], "settled")

        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 120 WHERE integration_key = 'godaddy'")
        _finish("godaddy", age=timedelta(hours=1))
        stale = self._read("godaddy", "domain")
        self.assertEqual(stale.rows, [])
        self.assertEqual(stale.source["outcome"], "unavailable")
        self.assertIn("stale", stale.source["error"])

    def test_a_partial_answer_stays_matched_when_one_dataset_is_unavailable(self):
        integration = integrations.get("github")
        generated = Generation(
            ok=True, integration=integration, integrations=[integration], lang="",
            datasets={
                "repos": {"rows": [{"name": "stemcell-agora"}], "source": {"outcome": "matched"}},
                "pulls": {"rows": [], "source": {"outcome": "unavailable", "error": "RuntimeError"}},
            },
        )
        answered = payload(generated, Scope("owner", frozenset({"devops"})))
        self.assertEqual(answered["outcome"], "matched")
        self.assertNotIn("error", answered)

    def test_query_history_keeps_failed_submissions_per_source_and_viewer(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "github", "description": "Test integration"},
        ]))
        owner_sub = str(self.owner.pk)
        first = upload(owner_sub, "first.csv", b"name,total\nAlice,2\n")
        second = upload(owner_sub, "second.csv", b"name,total\nBob,4\n")
        first_key, second_key = f"doc-{first.pk}", f"doc-{second.pk}"
        ask_url = "/monitor/analytics/ask/query"

        def submit(question, **sources):
            return self.client.post(
                ask_url, {"question": question, **sources}, content_type="application/json", HTTP_HOST=HOST,
            )

        def history(path="/monitor/analytics/"):
            response = self.client.get(path, HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            return response.context["query_history"]

        other = member(self.owner, self.world.acme, "history-viewer@example.test", (self.world.north, "agora.site_user"))
        with patch("apps.moab.integrations.generate", side_effect=RuntimeError("reader failed")), patch(
            "apps.moab.query_views.logger.exception",
        ):
            for index in range(26):
                self.assertEqual(submit(f"GitHub {index}", integration="github").json()["outcome"], "unavailable")
            submit("Across sources", integrations=["github", first_key, first_key])
            submit("Second document", integration=second_key)
            self.assertEqual(submit("ABOS question").status_code, 400)
            self.assertEqual(submit("   ", integration="github").status_code, 400)
            self.client.logout()
            self.client.force_login(other)
            submit("Attempt to use another viewer's document", integration=first_key)
            self.assertEqual(history(), {})

        self.client.logout()
        self.client.force_login(self.owner)
        expected = {
            "abos": ["ABOS question"],
            "github": [f"GitHub {index}" for index in range(2, 26)] + ["Across sources"],
            first_key: ["Across sources"],
            second_key: ["Second document"],
        }
        self.assertEqual(history(), expected)
        self.assertEqual(history("/monitor/analytics/ask/"), expected)

    def test_votes_are_recorded_changed_and_read_back_per_user(self):
        token = signing.dumps({
            "sub": str(self.owner.pk), "interaction": "board-158",
            "spec": {"keys": "github", "queries": [], "lang": "", "summary": ""},
            "question": "Show repositories",
        }, salt=SALT, compress=True)
        body = {"answer": token, "interaction": "board-158"}

        def post(extra=None):
            sent = dict(body)
            if extra is not None:
                sent.update(extra)
            return self.client.post("/monitor/analytics/ask/vote", sent, content_type="application/json", HTTP_HOST=HOST)

        self.assertEqual(post().json(), {"vote": ""})
        self.assertEqual(post({"vote": "up"}).json(), {"vote": "up"})
        self.assertEqual(post().json(), {"vote": "up"})
        self.assertEqual(post({"vote": "down"}).json(), {"vote": "down"})
        self.assertEqual(post().json(), {"vote": "down"})
        self.assertEqual(post({"vote": ""}).json(), {"vote": ""})
        self.assertEqual(post().json(), {"vote": ""})
        self.assertEqual(post({"vote": "sideways"}).status_code, 400)

        other = member(self.owner, self.world.acme, "viewer-158@example.test", (self.world.north, "agora.site_user"))
        self.client.force_login(other)
        self.assertEqual(post({"vote": "up"}).status_code, 404)

    def test_the_page_offers_ink_thumbs_and_a_caused_failure(self):
        response = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertContains(response, 'id="answer-feedback"')
        self.assertContains(response, 'aria-label="Thumbs up"')
        self.assertContains(response, 'aria-label="Thumbs down"')
        self.assertContains(response, "data-vote=")
        self.assertNotContains(response, "feedback-cats")
        css = (ROOT / "apps/moab/static/shell/shell.css").read_text()
        thumb = css.split(".thumb {", 1)[1].split("}", 1)[0]
        self.assertIn("border-radius:0", thumb)
        self.assertNotIn("border-radius:50%", thumb)
        self.assertIn('.thumb[aria-pressed="true"] { color:var(--dt-ink); }', css)
        self.assertNotIn('.thumb[aria-pressed="true"] { color:var(--dt-accent)', css)
        script = (ROOT / "apps/moab/static/shell/shell.js").read_text()
        self.assertIn("result.data.error", script)
        canvas = (ROOT / "apps/moab/static/shell/canvas.js").read_text()
        self.assertIn("unavailable", canvas)
