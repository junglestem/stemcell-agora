"""Per-integration bakeoff: the stored choice, the score order, and the collector tick."""
import json
import os
import signal
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet

from django.conf import settings
from django.core.management import call_command
from django.db import connection, connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from psycopg import sql

from apps.commondata.collector.vault import KEY_ENV
from apps.commondata.dbroles import DML, relation_grants
from apps.commondata.management.commands.seed_collector_config import INTEGRATIONS
from apps.core.logo_color import _parse_hex, _srgb_oklch, contrast
from apps.moab import bakeoff_loop, composer_client
from apps.moab.composer_client import Completion, ProviderError
from apps.moab.model_bakeoff import (
    SHOW_DATA, _blocker, decide, questions_for, rationale, reason_text, run_queued, score_document,
)
from apps.moab.model_registry import (
    BADGE_MUTED, BY_ID, CANDIDATES, PALETTE, add_model, backfill_initial_tunes, remove_model, resolve_model,
)
from apps.moab.read_models import staged
from apps.moab.tests.test_recertify import ENRICHED, _github_records, _stage
from config.testkit import RealCommitTestCase, World

SONNET = "anthropic/claude-sonnet-4.6"
MUSE = "meta/muse-wonder"
HOST = {"COMPOSER_API_KEY": "test-key", "COMPOSER_MODEL": "test/default"}


def _score(model_id, passes, stability, richness, relevance, cost):
    return {
        "id": model_id, "label": BY_ID[model_id].label, "passes": passes, "stability": stability,
        "richness": richness, "relevance": relevance, "cost": cost,
    }


def _hue_gap(color, banned):
    _lightness, chroma, hue = _srgb_oklch(*_parse_hex(color))
    if chroma < 0.04:
        return None
    gap = abs(hue - banned) % 360
    return min(gap, 360 - gap)


class ModelScoreTests(SimpleTestCase):
    def test_resolution_is_override_then_tuned_then_default(self):
        self.assertEqual(resolve_model(MUSE, SONNET, "test/default"), MUSE)
        self.assertEqual(resolve_model("  ", SONNET, "test/default"), SONNET)
        self.assertEqual(resolve_model(None, None, "test/default"), "test/default")
        self.assertEqual(resolve_model(None, None, None), "")

    def test_dec22_pass_patterns_pick_the_measured_winner(self):
        # The Dec 22 result is a scoring rule, not a live measurement.
        plaid_sonnet = _score(SONNET, 6, 2, 12, 6, 0.20)
        plaid_muse = _score(MUSE, 0, 2, 0, 0, 0.05)
        self.assertEqual(decide([plaid_muse, plaid_sonnet])[0], SONNET)
        self.assertIn("assisted passes", rationale([plaid_muse, plaid_sonnet]))
        home_muse = _score(MUSE, 6, 2, 9, 4, 0.40)
        home_sonnet = _score(SONNET, 0, 2, 0, 0, 0.01)
        self.assertEqual(decide([home_sonnet, home_muse])[0], MUSE)

    def test_rank_is_passes_then_stability_then_board_then_cost_then_id(self):
        tied = [_score(MUSE, 4, 2, 3, 1, 0.5), _score(SONNET, 4, 2, 3, 1, 0.5)]
        self.assertEqual(decide(tied)[0], SONNET)
        self.assertIn("model id", rationale(tied))
        cheaper = [_score(MUSE, 4, 2, 3, 1, 0.1), _score(SONNET, 4, 2, 3, 1, 0.2)]
        self.assertEqual(decide(cheaper)[0], MUSE)
        self.assertIn("cost", rationale(cheaper))
        unknown = [_score(MUSE, 4, 2, 3, 1, None), _score(SONNET, 4, 2, 3, 1, 0.2)]
        self.assertEqual(decide(unknown)[0], SONNET)
        richer = [_score(MUSE, 4, 2, 1, 0, 0.1), _score(SONNET, 4, 2, 3, 1, 0.9)]
        self.assertEqual(decide(richer)[0], SONNET)
        self.assertIn("richness", rationale(richer))

    def test_a_deployed_tune_reports_scores_without_the_run_text(self):
        from apps.moab.deployed_tune import enable_payload, first_enable_choice, never_tuned_gaps, score_record

        record = score_record({
            "winner": SONNET, "applied": True, "status": "scored", "reason": "", "rationale": "passes",
            "candidates": [_score(SONNET, 6, 2, 12, 6, 0.2)],
            "runs": [{"model": SONNET, "question": "Show my account balances and recent transactions"}],
        })
        self.assertNotIn("runs", record)
        self.assertEqual(record["winner"], SONNET)
        self.assertEqual(record["candidates"][0]["passes"], 6)
        rows = [
            {"key": "square", "enabled": False, "tune_state": "never", "ready": True},
            {"key": "analytics", "enabled": False, "tune_state": "never", "ready": True},
            {"key": "plaid", "enabled": True, "tune_state": "tuned", "ready": True},
            {"key": "proxmox", "enabled": False, "tune_state": "never", "ready": False,
             "missing_credentials": ["PROXMOX_TOKEN_SECRET"], "missing_settings": []},
        ]
        self.assertEqual(first_enable_choice(rows), "analytics")
        self.assertEqual(never_tuned_gaps(rows), [{
            "integration": "proxmox", "credentials": ["PROXMOX_TOKEN_SECRET"], "settings": [],
        }])
        self.assertEqual(first_enable_choice([rows[0]]), "square")
        payload = enable_payload({
            "department": "", "catalog_department": "finance",
            "fields": ("SQUARE_ENVIRONMENT", "SQUARE_LOCATION_IDS"),
            "settings": {
                "SQUARE_ENVIRONMENT": "sandbox", "SQUARE_LOCATION_IDS": "L1",
                "SQUARE_ACCESS_TOKEN": "secret-token",
            },
        })
        self.assertEqual(payload["department"], "finance")
        self.assertNotIn("SQUARE_ACCESS_TOKEN", payload)
        steadier = [_score(MUSE, 4, 1, 9, 9, 0.01), _score(SONNET, 4, 2, 1, 0, 0.9)]
        self.assertEqual(decide(steadier)[0], SONNET)
        self.assertIn("repeat-stability", rationale(steadier))

    def test_a_caught_run_says_it_failed_and_will_retry(self):
        self.assertEqual(
            reason_text("RuntimeError"),
            "This tune failed (RuntimeError), so Auto-tune will retry.",
        )
        self.assertNotIn("has not run", reason_text("OperationalError"))
        self.assertIn("has not run", reason_text("composer_not_configured"))
        self.assertEqual(reason_text(""), "")
        self.assertEqual(reason_text("not_a_known_code"), "This tune has not run.")

    def test_a_stored_rationale_is_the_scores(self):
        runs = []
        for model, passed in ((SONNET, True), (MUSE, False)):
            for question in questions_for("plaid"):
                for repeat in (1, 2, 3):
                    runs.append({
                        "model": model, "question": question, "repeat": repeat,
                        "specific": question != SHOW_DATA, "passed": passed,
                        "richness": 3 if passed else 0, "cost": 0.01, "unavailable": False,
                    })
        document = score_document(runs)
        self.assertEqual(document["rationale"], rationale(document["candidates"]))
        self.assertEqual(document["winner"], SONNET)
        self.assertTrue(document["applied"])
        running = score_document(runs, running=True)
        self.assertFalse(running["applied"])
        self.assertIsNone(running["winner"])
        self.assertEqual(running["reason"], "running")
        for run in runs:
            run["unavailable"] = run["question"] == SHOW_DATA and run["repeat"] == 3
        excluded = score_document(runs)
        self.assertFalse(excluded["applied"])
        self.assertIsNone(excluded["winner"])
        self.assertEqual(excluded["reason"], "provider")
        self.assertEqual(excluded["candidates"], [])
        self.assertCountEqual(excluded["excluded_models"], [SONNET, MUSE])
        for run in runs:
            run["passed"] = False
            run["richness"] = 0
            run["unavailable"] = False
        blank = score_document(runs)
        self.assertEqual(blank["status"], "scored")
        self.assertFalse(blank["applied"])
        self.assertIsNone(blank["winner"])
        self.assertEqual(blank["reason"], "no_assisted_pass")
        self.assertTrue(blank["candidates"])
        self.assertTrue(all(item["passes"] == 0 for item in blank["candidates"]))
        self.assertEqual(blank["rationale"], "")

    def test_a_dummy_owner_alias_blocks_before_any_owner_read(self):
        with override_settings(
            COMPOSER_API_KEY="test-key",
            COMPOSER_MODEL="test/default",
            AGORA_DB_ALIAS="default",
            DATABASES={"default": {"ENGINE": "django.db.backends.dummy"}},
        ), patch.object(staged, "connections", {"moab_ro": object()}):
            self.assertEqual(_blocker(), "owner_reads_unavailable")

    def test_every_integration_has_a_specific_ask(self):
        for key, *_rest in INTEGRATIONS:
            show, specific = questions_for(key)
            self.assertEqual(show, SHOW_DATA)
            self.assertNotEqual(specific, SHOW_DATA)

    def test_model_colors_stay_off_the_health_hues(self):
        self.assertEqual(
            [spec.pair() for spec in CANDIDATES],
            [PALETTE[0], PALETTE[1]],
        )
        for pair in PALETTE:
            for color in pair:
                for banned in (25, 85, 150):
                    gap = _hue_gap(color, banned)
                    if gap is None:
                        continue
                    self.assertGreater(gap, 20, f"{pair} {color} near hue {banned}")
            light_fill, light_ink, dark_fill, dark_ink = (_parse_hex(color) for color in pair)
            self.assertGreaterEqual(contrast(light_ink, light_fill), 4.5)
            self.assertGreaterEqual(contrast(dark_ink, dark_fill), 4.5)
            self.assertGreaterEqual(contrast(_parse_hex("#181819"), light_fill), 4.5)
            self.assertGreaterEqual(contrast(_parse_hex("#f8f6f0"), dark_fill), 4.5)
            for light_muted, dark_muted in BADGE_MUTED:
                self.assertGreaterEqual(contrast(_parse_hex(light_muted), light_fill), 4.5, pair)
                self.assertGreaterEqual(contrast(_parse_hex(dark_muted), dark_fill), 4.5, pair)

    def test_tune_writes_belong_to_agora_app(self):
        grants = relation_grants("collector_integration")
        self.assertEqual(grants["agora_app"], set(DML))
        self.assertEqual(grants["agora_collector"], {"SELECT"})
        registry = relation_grants("composer_model")
        self.assertEqual(registry["agora_app"], set(DML))
        self.assertNotIn("agora_collector", registry)


class BakeoffLoopTests(SimpleTestCase):
    def setUp(self):
        bakeoff_loop._started = False

    def test_only_the_deployed_web_process_starts_the_loop(self):
        web = {"AGORA_APP_DATABASE_URL": "postgres://agora_app@db/agora", "AGORA_PROCESS_ROLE": "web"}
        gunicorn = ["/usr/bin/gunicorn", "config.wsgi:application"]
        self.assertTrue(bakeoff_loop.should_start(web, gunicorn))
        self.assertFalse(bakeoff_loop.should_start(
            {"AGORA_APP_DATABASE_URL": web["AGORA_APP_DATABASE_URL"], "AGORA_PROCESS_ROLE": "collector"},
            gunicorn,
        ))
        self.assertFalse(bakeoff_loop.should_start({"AGORA_PROCESS_ROLE": "web"}, gunicorn))
        self.assertFalse(bakeoff_loop.should_start(web, ["manage.py", "run_collector"]))
        self.assertFalse(bakeoff_loop.should_start(web, ["python", "-m", "relay"]))

    def test_start_launches_one_daemon_on_the_web_process(self):
        launched = []

        class FakeThread:
            def __init__(self, target, name, daemon):
                self.target = target
                self.name = name
                self.daemon = daemon

            def start(self):
                launched.append(self)

        environ = {"AGORA_APP_DATABASE_URL": "postgres://agora_app@db/agora"}
        argv = ["gunicorn", "config.wsgi:application"]
        with patch.object(bakeoff_loop.threading, "Thread", FakeThread):
            self.assertTrue(bakeoff_loop.start(environ, argv))
            self.assertFalse(bakeoff_loop.start(environ, argv))
        self.assertEqual(len(launched), 1)
        self.assertEqual(launched[0].name, "agora-model-bakeoff")
        self.assertTrue(launched[0].daemon)
        bakeoff_loop._started = False
        self.assertFalse(bakeoff_loop.start(
            {"AGORA_PROCESS_ROLE": "collector", "AGORA_APP_DATABASE_URL": environ["AGORA_APP_DATABASE_URL"]},
            argv,
        ))
        self.assertEqual(len(launched), 1)

    def test_a_failed_tick_stays_on_the_minute_schedule(self):
        calls = []

        def run():
            calls.append("tick")
            raise RuntimeError("postgres://agora_app:secret@db/agora")

        def sleep(seconds):
            calls.append(seconds)
            raise StopIteration

        with patch("sys.stderr", StringIO()) as err:
            with self.assertRaises(StopIteration):
                bakeoff_loop.loop(run=run, sleep=sleep)
        self.assertEqual(calls, ["tick", bakeoff_loop.INTERVAL_SECONDS])
        self.assertEqual(err.getvalue(), "model bakeoff tick failed RuntimeError\n")


@override_settings(**HOST)
class ModelRecordTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())
        # The fixture stands in for rows migration 0019 already tuned. The seed itself does not.
        with connection.cursor() as cursor:
            backfill_initial_tunes(cursor)

    def setUp(self):
        self.client.force_login(self.world.olive)
        patcher = patch.dict(os.environ, {KEY_ENV: Fernet.generate_key().decode()})
        patcher.start()
        self.addCleanup(patcher.stop)

    def detail(self, key):
        return reverse("console:partner_integration_detail", args=[key])

    def test_verify_deployed_tunes_stops_before_the_provider_without_the_web_role(self):
        from django.core.management.base import CommandError

        out = StringIO()
        with patch("apps.moab.composer_client.complete") as calls, self.assertRaises(CommandError):
            call_command("verify_deployed_tunes", stdout=out)
        calls.assert_not_called()
        self.assertIn("HANDOFF_RESULT", out.getvalue())
        self.assertIn("owner_reads_unavailable", out.getvalue())

    def _row(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT model_override, tuned_model, tune_state, bakeoff
                FROM collector_integration WHERE integration_key = %s
            """, [key])
            override, tuned, state, bakeoff = cursor.fetchone()
        if isinstance(bakeoff, str):
            bakeoff = json.loads(bakeoff)
        return override, tuned, state, bakeoff

    def test_legacy_backfill_writes_the_dec22_selections_and_does_not_clobber_them(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET model_override = NULL, tuned_model = NULL, tune_state = 'never', tuned_at = NULL
                WHERE integration_key IN ('github', 'homeassistant', 'square')
            """)
            backfill_initial_tunes(cursor)
        self.assertEqual(self._row("github")[:3], (None, SONNET, "tuned"))
        self.assertEqual(self._row("homeassistant")[:3], (None, MUSE, "tuned"))
        self.assertEqual(self._row("square")[:3], (None, None, "never"))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET model_override = %s, tuned_model = NULL, tune_state = 'never', tuned_at = NULL
                WHERE integration_key = 'plaid'
            """, [MUSE])
            backfill_initial_tunes(cursor)
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        self.assertEqual(self._row("plaid")[:3], (MUSE, None, "never"))
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)
        self.assertEqual(composer_client.model_for_integration("plaid"), MUSE)
        self.assertEqual(composer_client.model_for_integration("square"), "test/default")
        self.assertEqual(composer_client.model_for_integration(None), "test/default")

    def test_a_freshly_seeded_row_stays_untuned_until_it_is_enabled(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = false, department_code = NULL, department_tenant_id = NULL,
                    model_override = NULL, tuned_model = NULL, tune_state = 'never',
                    tuned_at = NULL, tune_due_at = NULL, bakeoff = NULL
                WHERE integration_key = 'github'
            """)
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        self.assertEqual(self._row("github")[:3], (None, None, "never"))
        with patch("apps.moab.composer_client.complete") as calls:
            saved = self.client.post(self.detail("github"), {
                "action": "save", "department": "operations", "GITHUB_TOKEN": "fixture-original",
            })
        self.assertEqual(saved.status_code, 302)
        calls.assert_not_called()
        self.assertEqual(self._row("github")[:3], (None, None, "tuning"))
        self.assertEqual(self._row("homeassistant")[:3], (None, MUSE, "tuned"))

    def test_enabling_an_already_tuned_row_does_not_queue_another_bakeoff(self):
        with patch("apps.moab.composer_client.complete") as calls:
            saved = self.client.post(self.detail("render"), {
                "action": "save", "department": "operations",
                "RENDER_API_KEY": "fixture-render", "RENDER_OWNER_ID": "fixture-owner",
            })
        self.assertEqual(saved.status_code, 302)
        calls.assert_not_called()
        self.assertEqual(self._row("render")[:3], (None, MUSE, "tuned"))

    def test_a_manual_choice_persists_and_is_the_indicator(self):
        refused = self.client.post(self.detail("plaid"), {"action": "set_model", "model": "not-a-model"})
        self.assertContains(refused, "Choose a model from the list.", status_code=400)
        saved = self.client.post(self.detail("plaid"), {"action": "set_model", "model": MUSE})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self._row("plaid")[0], MUSE)
        self.assertEqual(self._row("github")[:2], (None, SONNET))
        self.assertEqual(composer_client.model_for_integration("plaid"), MUSE)
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)
        page = self.client.get(reverse("console:partner_integrations"))
        html = page.content.decode()
        # E16 table rows end at </tr>; the old card header no longer wraps the indicator.
        plaid = html[html.index('id="plaid"'):html.index("</tr>", html.index('id="plaid"'))]
        github = html[html.index('id="github"'):html.index("</tr>", html.index('id="github"'))]
        self.assertIn("#F3E5F5", plaid)
        self.assertIn("#4A148C", plaid)
        self.assertIn("Muse Wonder", plaid)
        self.assertIn("#E8EAF6", github)
        self.assertNotIn("#F3E5F5", github)
        detail = self.client.get(self.detail("plaid"))
        self.assertContains(detail, "#F3E5F5")
        self.assertContains(detail, 'value="meta/muse-wonder" selected')

    def test_auto_tune_marks_the_row_and_does_not_run_the_battery(self):
        with patch("apps.moab.composer_client.complete") as calls:
            saved = self.client.post(self.detail("github"), {"action": "auto_tune"})
        self.assertEqual(saved.status_code, 302)
        calls.assert_not_called()
        override, tuned, state, _bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, SONNET, "tuning"))
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)

    def test_a_single_unavailable_run_excludes_its_model_and_applies_the_other(self):
        self._assert_tune_excludes_sonnet(only_first=True)

    def test_a_fully_unavailable_model_is_excluded_and_the_other_is_applied(self):
        self._assert_tune_excludes_sonnet(only_first=False)

    def _assert_tune_excludes_sonnet(self, *, only_first):
        from apps.moab.integrations.generation import Generation

        self.client.post(self.detail("github"), {"action": "auto_tune"})
        sonnet_runs = 0

        def generate(question, key, scope, *, policy, model):
            nonlocal sonnet_runs
            if model == SONNET:
                sonnet_runs += 1
                if sonnet_runs == 1 or not only_first:
                    return Generation(outcome="unavailable")
            return self._passing_generation()

        self._run_github(generate_run=generate)
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, MUSE, "tuned"))
        self.assertTrue(bakeoff["applied"])
        self.assertEqual(bakeoff["winner"], MUSE)
        self.assertEqual(bakeoff["reason"], "")
        self.assertEqual(bakeoff["excluded_models"], [SONNET])
        self.assertEqual([item["id"] for item in bakeoff["candidates"]], [MUSE])
        unavailable = [
            (run["model"], run["question"], run["repeat"])
            for run in bakeoff["runs"] if run["unavailable"]
        ]
        expected = [
            (SONNET, question, repeat)
            for question in questions_for("github") for repeat in (1, 2, 3)
        ]
        self.assertEqual(unavailable, expected[:1] if only_first else expected)

    def test_a_provider_failure_does_not_replace_the_tuned_model(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuning', tune_due_at = NULL, model_override = %s
                WHERE integration_key = 'github'
            """, [MUSE])

        def complete(*args, **kwargs):
            raise ProviderError("HTTPError", 403)

        reads = (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )
        with reads[0], reads[1], reads[2], patch("apps.moab.composer_client.complete", side_effect=complete):
            self.assertEqual(run_queued(connection), "github")
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (MUSE, SONNET, "tuning"))
        self.assertEqual(bakeoff["status"], "pending")
        self.assertEqual(bakeoff["reason"], "provider")
        self.assertEqual(bakeoff["candidates"], [])
        self.assertCountEqual(bakeoff["excluded_models"], [SONNET, MUSE])
        self.assertFalse(bakeoff["applied"])
        self.assertIsNone(bakeoff["winner"])
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, reason_text("provider"))

    @override_settings(COMPOSER_API_KEY="", COMPOSER_MODEL="")
    def test_a_blocked_collector_records_pending_and_does_not_invent_a_winner(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuning', tune_due_at = NULL
                WHERE integration_key = 'square'
            """)
        with patch("apps.moab.composer_client.complete") as calls:
            self.assertIsNone(run_queued(connection))
            calls.assert_not_called()
        override, tuned, state, bakeoff = self._row("square")
        self.assertEqual((override, tuned, state), (None, None, "tuning"))
        self.assertEqual(bakeoff["status"], "pending")
        self.assertEqual(bakeoff["reason"], "composer_not_configured")
        self.assertIsNone(bakeoff["winner"])

    def test_one_tick_tunes_one_integration(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuning', tune_due_at = NULL, tuned_model = NULL, model_override = NULL
                WHERE integration_key IN ('analytics', 'github')
            """)
        calls = []

        def generate(*args, **kwargs):
            calls.append(args[1])
            from apps.moab.integrations.generation import Generation
            return Generation(
                ok=True, assist_applied=True, queries=[object(), object()],
                datasets={"results": {"rows": [{"ok": True}]}},
            )

        # Generate is replaced, so this does not read staged facts. The layout test below
        # is the one that reads through the moab_ro login.
        reads = (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )
        with reads[0], reads[1], reads[2], patch("apps.moab.model_bakeoff.integrations.generate", side_effect=generate):
            self.assertEqual(run_queued(connection), "analytics")
        self.assertEqual(set(calls), {"analytics"})
        self.assertEqual(self._row("analytics")[1:3], (SONNET, "tuned"))
        self.assertEqual(self._row("github")[2], "tuning")

    def _passing_generation(self):
        from apps.moab.integrations.generation import Generation
        return Generation(
            ok=True, assist_applied=True, queries=[object(), object()],
            datasets={"results": {"rows": [{"ok": True}]}},
        )

    def _run_github(self, during=None, *, generate_run=None):
        called = {"n": 0}

        def generate(*args, **kwargs):
            called["n"] += 1
            if called["n"] == 1 and during is not None:
                during()
            return self._passing_generation()

        reads = (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )
        with reads[0], reads[1], reads[2], patch(
            "apps.moab.model_bakeoff.integrations.generate", side_effect=generate_run or generate,
        ):
            self.assertEqual(run_queued(connection), "github")

    def _due(self, key="github"):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT tune_generation, override_generation, tune_clear_generation, tune_due_at
                FROM collector_integration WHERE integration_key = %s
            """, [key])
            return cursor.fetchone()

    def test_auto_tune_clears_only_the_override_from_that_request(self):
        saved = self.client.post(self.detail("github"), {"action": "set_model", "model": SONNET})
        self.assertEqual(saved.status_code, 302)
        queued = self.client.post(self.detail("github"), {"action": "auto_tune"})
        self.assertEqual(queued.status_code, 302)
        self.assertEqual(self._row("github")[:3], (SONNET, SONNET, "tuning"))
        self._run_github()
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, SONNET, "tuned"))
        self.assertTrue(bakeoff["applied"])
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)

    def test_a_manual_choice_saved_after_auto_tune_survives_the_winner(self):
        queued = self.client.post(self.detail("github"), {"action": "auto_tune"})
        self.assertEqual(queued.status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tuned_model = NULL
                WHERE integration_key = 'github'
            """)

        def choose_muse():
            saved = self.client.post(self.detail("github"), {"action": "set_model", "model": MUSE})
            self.assertEqual(saved.status_code, 302)

        self._run_github(choose_muse)
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (MUSE, SONNET, "tuned"))
        self.assertTrue(bakeoff["applied"])
        self.assertEqual(bakeoff["winner"], SONNET)
        self.assertEqual(composer_client.model_for_integration("github"), MUSE)
        self.assertEqual(self._due()[1], 1)

    def test_an_older_completion_does_not_consume_a_newer_auto_tune(self):
        queued = self.client.post(self.detail("github"), {"action": "auto_tune"})
        self.assertEqual(queued.status_code, 302)

        def request_again():
            again = self.client.post(self.detail("github"), {"action": "auto_tune"})
            self.assertEqual(again.status_code, 302)

        self._run_github(request_again)
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, SONNET, "tuning"))
        self.assertIsNone(bakeoff)
        generation, _override_generation, _clear, due = self._due()
        self.assertEqual(generation, 2)
        self.assertIsNone(due)
        self._run_github()
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, state), (None, "tuned"))
        self.assertEqual(tuned, SONNET)
        self.assertTrue(bakeoff["applied"])
        self.assertEqual(self._due()[0], 2)

    def test_a_zero_row_update_reports_the_scores_as_not_applied(self):
        from apps.moab.management.commands.verify_deployed_tunes import MARKER, Command

        bumped = {"done": False}

        def generate(*args, **kwargs):
            if not bumped["done"]:
                bumped["done"] = True
                again = self.client.post(self.detail("github"), {"action": "auto_tune"})
                self.assertEqual(again.status_code, 302)
            return self._passing_generation()

        reads = (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )
        from apps.moab.model_bakeoff import _run_one

        documents = []

        def spy(*args, **kwargs):
            document = _run_one(*args, **kwargs)
            documents.append(document)
            return document

        out = StringIO()
        command = Command(stdout=out, stderr=StringIO())
        with reads[0], reads[1], reads[2], patch(
            "apps.moab.model_bakeoff.integrations.generate", side_effect=generate,
        ), patch("apps.moab.management.commands.verify_deployed_tunes._run_one", spy):
            failed = command._entry(connection, [{"key": "github"}], "github", "auto_tune")
        self.assertTrue(failed)
        self.assertEqual(len(documents), 1)
        self.assertFalse(documents[0]["applied"])
        self.assertEqual(documents[0]["status"], "superseded")
        self.assertEqual(documents[0]["reason"], "superseded")
        self.assertEqual(documents[0]["winner"], SONNET)
        self.assertTrue(any(item["passes"] > 0 for item in documents[0]["candidates"]))
        lines = [line for line in out.getvalue().splitlines() if line.startswith(MARKER)]
        self.assertEqual(len(lines), 1)
        payload = json.loads(lines[0].split(MARKER, 1)[1].strip())
        self.assertFalse(payload["applied"])
        self.assertEqual(payload["status"], "superseded")
        self.assertEqual(payload["reason"], "superseded")
        self.assertEqual(payload["winner"], SONNET)
        self.assertTrue(any(item["passes"] > 0 for item in payload["candidates"]))
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, SONNET, "tuning"))
        self.assertIsNone(bakeoff)
        self.assertEqual(self._due()[0], 2)


# Test-only login password. Not a deployment secret.
MOAB_RO_PASSWORD = "bakeoff-moab-ro-test"


@override_settings(**HOST)
class DeploymentLayoutTests(RealCommitTestCase):
    """Auto-tune and first enable finish on the deployment's reader role.

    ``moab_ro`` is a second login with that role's read-only defaults. The test
    connection is the writer. Nothing maps the staged-reader alias onto the writer.
    """

    @classmethod
    def ensure_connection_patch_method(cls):
        real_ensure_connection = BaseDatabaseWrapper.ensure_connection
        parent = super().ensure_connection_patch_method()

        def patched_ensure_connection(self, *args, **kwargs):
            if self.alias == "moab_ro":
                return real_ensure_connection(self, *args, **kwargs)
            return parent(self, *args, **kwargs)

        return patched_ensure_connection

    @classmethod
    def setUpClass(cls):
        cls._cleaned = False
        cls._alias_installed = False
        cls._created_role = False
        cls._previous_password = None
        cls._restore_password = False
        cls._extra_revokes = []
        super().setUpClass()
        try:
            cls._install_moab_ro_connection()
            cls._provision_moab_ro_role()
        except Exception:
            cls._cleanup_role()
            raise
        cls.addClassCleanup(cls._cleanup_role)

    def setUp(self):
        self.world = World()
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        self.client.force_login(self.world.olive)
        patcher = patch.dict(os.environ, {KEY_ENV: Fernet.generate_key().decode()})
        patcher.start()
        self.addCleanup(patcher.stop)
        _stage("github", _github_records())

    def detail(self, key="github"):
        return reverse("console:partner_integration_detail", args=[key])

    def _row(self, key="github"):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT model_override, tuned_model, tune_state, bakeoff
                FROM collector_integration WHERE integration_key = %s
            """, [key])
            override, tuned, state, bakeoff = cursor.fetchone()
        if isinstance(bakeoff, str):
            bakeoff = json.loads(bakeoff)
        return override, tuned, state, bakeoff

    def _enable(self):
        saved = self.client.post(self.detail(), {
            "action": "save", "department": "operations", "GITHUB_TOKEN": "fixture-original",
        })
        self.assertEqual(saved.status_code, 302)

    def _answers(self, sonnet_passes):
        def complete(messages, *, model=None, **kwargs):
            if sonnet_passes and model == SONNET:
                return Completion(json.dumps(ENRICHED), model, 10, 20, 5, 0.02)
            return Completion(json.dumps({"cannot_answer": "no"}), model, 10, 20, 5, 0.01)

        return complete

    def _run(self, complete, *, expect_read):
        with connections["moab_ro"].cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertEqual(cursor.fetchone()[0], "moab_ro")
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            self.assertNotEqual(cursor.fetchone()[0], "moab_ro")
        with CaptureQueriesContext(connections["moab_ro"]) as captured, patch(
            "apps.moab.composer_client.complete", side_effect=complete,
        ):
            call_command("run_model_bakeoff", stdout=StringIO())
        # A refusal answers before it reads. A pass reads staged rows through moab_ro.
        if expect_read:
            self.assertTrue(any("v_shared_current_facts" in query["sql"] for query in captured.captured_queries))

    def test_first_enable_and_auto_tune_complete_through_the_staged_reader(self):
        self.assertEqual(self._row()[:3], (None, None, "never"))
        with patch("apps.moab.composer_client.complete") as calls:
            self._enable()
            calls.assert_not_called()
        self.assertEqual(self._row()[:3], (None, None, "tuning"))
        self._run(self._answers(True), expect_read=True)
        override, tuned, state, bakeoff = self._row()
        self.assertEqual((override, tuned, state), (None, SONNET, "tuned"))
        self.assertTrue(bakeoff["applied"])
        self.assertEqual(bakeoff["winner"], SONNET)
        self.assertIn("assisted passes", bakeoff["rationale"])
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)
        self.assertEqual(self._row("homeassistant")[:3], (None, None, "never"))
        page = self.client.get(reverse("console:partner_integrations"))
        self.assertContains(page, 'data-model="anthropic/claude-sonnet-4.6"')
        self.assertContains(page, "#E8EAF6")
        detail = self.client.get(self.detail())
        self.assertContains(detail, "Tuned")
        self.assertContains(detail, bakeoff["rationale"])

        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_integration SET model_override = %s WHERE integration_key = 'github'",
                [MUSE],
            )
        with patch("apps.moab.composer_client.complete") as calls:
            saved = self.client.post(self.detail(), {"action": "auto_tune"})
            calls.assert_not_called()
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self._row()[:3], (MUSE, SONNET, "tuning"))
        self.assertEqual(composer_client.model_for_integration("github"), MUSE)
        self._run(self._answers(True), expect_read=True)
        override, tuned, state, bakeoff = self._row()
        self.assertEqual((override, tuned, state), (None, SONNET, "tuned"))
        self.assertTrue(bakeoff["applied"])
        self.assertEqual(bakeoff["winner"], SONNET)
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)

    def test_killed_web_worker_leaves_progress_and_the_next_tick_recovers(self):
        self._enable()
        answer = self._answers(True)
        calls = 0

        def interrupt(messages, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                os.kill(os.getpid(), signal.SIGKILL)
            return answer(messages, **kwargs)

        # Force the worker to open its own sessions, including the advisory lock.
        connections.close_all()
        pid = os.fork()
        if pid == 0:
            try:
                with patch.object(composer_client, "complete", side_effect=interrupt):
                    bakeoff_loop.run_once()
            finally:
                os._exit(1)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status))
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)

        pending = self._row()[3]
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["reason"], "running")
        self.assertEqual(len(pending["runs"]), 1)
        self.assertContains(self.client.get(self.detail()), reason_text("running"))
        with patch.object(composer_client, "complete") as complete:
            bakeoff_loop.run_once()
        complete.assert_not_called()

        # Advance the lease clock by six minutes without waiting in real time.
        self._age_lease(6)

        def recover(messages, **kwargs):
            retry = self._row()[3]
            self.assertEqual(retry["status"], "pending")
            self.assertEqual(retry["interruption"]["reason"], "interrupted")
            self.assertEqual(retry["interruption"]["at"], pending["at"])
            self.assertEqual(retry["interruption"]["runs"], pending["runs"])
            return answer(messages, **kwargs)

        with patch.object(composer_client, "complete", side_effect=recover):
            bakeoff_loop.run_once()
        _, winner, state, settled = self._row()
        self.assertEqual((winner, state), (SONNET, "tuned"))
        self.assertTrue(settled["applied"])
        self.assertEqual(settled["interruption"]["runs"], pending["runs"])

    def test_each_completed_generation_renews_the_live_lease(self):
        self._enable()
        answer = self._answers(True)
        calls = 0

        def complete(messages, **kwargs):
            nonlocal calls
            progress = self._row()[3]
            self.assertEqual(len(progress["runs"]), calls)
            self.assertEqual(progress["status"], "pending")
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT tune_due_at > clock_timestamp() + interval '4 minutes'
                    FROM collector_integration WHERE integration_key = 'github'
                """)
                self.assertTrue(cursor.fetchone()[0])
            # Simulate four minutes passing during each generation.
            self._age_lease(4)
            calls += 1
            return answer(messages, **kwargs)

        self._run(complete, expect_read=True)
        self.assertGreater(calls * 4, 30)
        self.assertEqual(self._row()[:3], (None, SONNET, "tuned"))

    def _age_lease(self, minutes):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_due_at = tune_due_at - make_interval(mins => %s)
                WHERE integration_key = 'github'
            """, [minutes])

    def test_auto_tune_retries_if_the_winner_is_removed_during_the_battery(self):
        model_id = "test/removed-winner"
        owner = {"actor": self.world.olive, "node": self.world.acme_root}
        with patch.object(composer_client, "list_models", return_value=[{"id": model_id, "label": "Winner"}]):
            add_model(**owner, model_id=model_id)
        self._enable()
        saved = self.client.post(self.detail(), {"action": "set_model", "model": MUSE})
        self.assertEqual(saved.status_code, 302)
        queued = self.client.post(self.detail(), {"action": "auto_tune"})
        self.assertEqual(queued.status_code, 302)
        removed = False

        def complete(messages, *, model=None, **kwargs):
            nonlocal removed
            if model == model_id and not removed:
                remove_model(**owner, model_id=model_id)
                removed = True
            body = ENRICHED if model == model_id else {"cannot_answer": "no"}
            return Completion(json.dumps(body), model, 10, 20, 5, 0.01)

        self._run(complete, expect_read=True)
        self.assertTrue(removed)
        override, tuned, state, bakeoff = self._row()
        self.assertEqual((override, tuned, state), (MUSE, None, "tuning"))
        self.assertFalse(bakeoff["applied"])
        self.assertEqual(bakeoff["winner"], model_id)
        self.assertEqual(bakeoff["reason"], "winner_removed")

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET tune_due_at = now() WHERE integration_key = 'github'
            """)
        self._run(self._answers(True), expect_read=True)
        self.assertEqual(self._row()[:3], (None, SONNET, "tuned"))

    def test_a_foreground_completion_is_not_charged_to_the_candidate(self):
        self._enable()

        def complete(messages, *, model=None, **kwargs):
            if model != "foreground/other":
                # A request on this same worker enters complete while the candidate runs.
                composer_client.complete(messages, model="foreground/other")
            body = ENRICHED if model == SONNET else {"cannot_answer": "no"}
            cost = 7.5 if model == "foreground/other" else 0.03
            return Completion(json.dumps(body), model or "", 10, 20, 5, cost)

        self._run(complete, expect_read=True)
        _override, tuned, state, bakeoff = self._row()
        self.assertEqual((tuned, state), (SONNET, "tuned"))
        self.assertTrue(bakeoff["runs"])
        for run in bakeoff["runs"]:
            self.assertEqual(run["cost"], 0.03)
        for candidate in bakeoff["candidates"]:
            self.assertLess(candidate["cost"], 1)

    def test_an_all_refusal_keeps_the_previous_selection_and_shows_the_scores(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET model_override = %s, tuned_model = %s, tune_state = 'tuning', tune_due_at = NULL
                WHERE integration_key = 'github'
            """, [MUSE, SONNET])
        self._run(self._answers(False), expect_read=False)
        override, tuned, state, bakeoff = self._row()
        self.assertEqual((override, tuned, state), (MUSE, SONNET, "tuning"))
        self.assertEqual(bakeoff["status"], "scored")
        self.assertFalse(bakeoff["applied"])
        self.assertIsNone(bakeoff["winner"])
        self.assertEqual(bakeoff["reason"], "no_assisted_pass")
        self.assertTrue(bakeoff["candidates"])
        self.assertTrue(all(item["passes"] == 0 for item in bakeoff["candidates"]))
        self.assertEqual(composer_client.model_for_integration("github"), MUSE)
        detail = self.client.get(self.detail())
        self.assertContains(detail, 'id="tune-state">Tuning')
        self.assertContains(detail, reason_text("no_assisted_pass"))
        self.assertContains(detail, "0 passes")

    @classmethod
    def _install_moab_ro_connection(cls):
        if "moab_ro" in connections.settings:
            return
        base = connections["default"].settings_dict
        entry = {
            "ENGINE": base["ENGINE"],
            "NAME": base["NAME"],
            "USER": "moab_ro",
            "PASSWORD": MOAB_RO_PASSWORD,
            "HOST": base["HOST"],
            "PORT": base["PORT"],
            "ATOMIC_REQUESTS": False,
            "AUTOCOMMIT": True,
            "CONN_MAX_AGE": 0,
            "CONN_HEALTH_CHECKS": False,
            "OPTIONS": dict(base.get("OPTIONS") or {}),
            "TIME_ZONE": base.get("TIME_ZONE"),
            "TEST": {
                "CHARSET": None, "COLLATION": None, "MIGRATE": False, "MIRROR": "default", "NAME": None,
            },
        }
        settings.DATABASES["moab_ro"] = entry
        if connections.settings is not settings.DATABASES:
            connections.settings["moab_ro"] = entry
        cls._alias_installed = True

    @classmethod
    def _provision_moab_ro_role(cls):
        password = connections.settings["moab_ro"]["PASSWORD"]
        with connection.cursor() as cursor:
            if connection.in_atomic_block or not connection.get_autocommit():
                raise RuntimeError("moab_ro provisioning must run outside a transaction")
            cursor.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", ["moab_ro"])
            row = cursor.fetchone()
            if row is None:
                cursor.execute(
                    "CREATE ROLE moab_ro LOGIN PASSWORD %s "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS",
                    [password],
                )
                cursor.execute("ALTER ROLE moab_ro SET search_path = public, operational, financial, people")
                cursor.execute("ALTER ROLE moab_ro SET default_transaction_read_only = on")
                cursor.execute("ALTER ROLE moab_ro SET lock_timeout = '2s'")
                cursor.execute("ALTER ROLE moab_ro SET statement_timeout = '15s'")
                cursor.execute("ALTER ROLE moab_ro SET idle_in_transaction_session_timeout = '15s'")
                cls._created_role = True
            elif cls._alias_installed:
                cls._previous_password = row[0]
                cls._restore_password = True
                cursor.execute("ALTER ROLE moab_ro PASSWORD %s", [password])
            database = connection.settings_dict["NAME"]
            cls._grant_if_missing(
                cursor,
                "SELECT has_database_privilege('moab_ro', %s, 'CONNECT')",
                [database],
                sql.SQL("GRANT CONNECT ON DATABASE {} TO moab_ro").format(sql.Identifier(database)),
                sql.SQL("REVOKE CONNECT ON DATABASE {} FROM moab_ro").format(sql.Identifier(database)),
            )
            cls._grant_if_missing(
                cursor, "SELECT has_schema_privilege('moab_ro', 'public', 'USAGE')", [],
                "GRANT USAGE ON SCHEMA public TO moab_ro", "REVOKE USAGE ON SCHEMA public FROM moab_ro",
            )
            cls._grant_if_missing(
                cursor,
                "SELECT has_table_privilege('moab_ro', 'public.v_shared_current_facts', 'SELECT')",
                [],
                "GRANT SELECT ON TABLE public.v_shared_current_facts TO moab_ro",
                "REVOKE SELECT ON TABLE public.v_shared_current_facts FROM moab_ro",
            )
            cls._grant_if_missing(
                cursor,
                "SELECT has_function_privilege('moab_ro', 'public.fact_domain_key(text)', 'EXECUTE')",
                [],
                "GRANT EXECUTE ON FUNCTION public.fact_domain_key(text) TO moab_ro",
                "REVOKE EXECUTE ON FUNCTION public.fact_domain_key(text) FROM moab_ro",
            )

    @classmethod
    def _grant_if_missing(cls, cursor, check_sql, params, grant_sql, revoke_sql):
        cursor.execute(check_sql, params)
        if cursor.fetchone()[0]:
            return
        cursor.execute(grant_sql)
        cls._extra_revokes.append(revoke_sql)

    @classmethod
    def _cleanup_role(cls):
        if cls._cleaned:
            return
        cls._cleaned = True
        if "moab_ro" in connections.settings and hasattr(connections._connections, "moab_ro"):
            connections["moab_ro"].close()
            delattr(connections._connections, "moab_ro")
        connection.close()
        connection.ensure_connection()
        if not connection.get_autocommit():
            connection.set_autocommit(True)
        with connection.cursor() as cursor:
            if cls._created_role:
                cursor.execute("DROP OWNED BY moab_ro")
                cursor.execute("DROP ROLE moab_ro")
            else:
                for revoke in cls._extra_revokes:
                    cursor.execute(revoke)
                if cls._restore_password:
                    if cls._previous_password is None:
                        cursor.execute("ALTER ROLE moab_ro PASSWORD NULL")
                    else:
                        cursor.execute(
                            "UPDATE pg_authid SET rolpassword = %s WHERE rolname = 'moab_ro'",
                            [cls._previous_password],
                        )
        if cls._alias_installed:
            settings.DATABASES.pop("moab_ro", None)
            if connections.settings is not settings.DATABASES:
                connections.settings.pop("moab_ro", None)
            cls._alias_installed = False
