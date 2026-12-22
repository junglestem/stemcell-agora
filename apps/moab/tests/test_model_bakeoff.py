"""Per-integration bakeoff: the stored choice, the score order, and the collector tick."""
import json
import os
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet

from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.commondata.collector.vault import KEY_ENV
from apps.commondata.dbroles import INTEGRATION_MODEL_COLUMNS
from apps.commondata.management.commands.seed_collector_config import INTEGRATIONS
from apps.core.logo_color import _parse_hex, _srgb_oklch, contrast
from apps.moab import composer_client
from apps.moab.composer_client import Completion, ProviderError
from apps.moab.model_bakeoff import (
    SHOW_DATA, decide, questions_for, rationale, reason_text, run_queued, score_document,
)
from apps.moab.model_registry import BY_ID, CANDIDATES, resolve_model
from apps.moab.read_models import staged
from apps.moab.tests.test_recertify import ENRICHED, _github_records, _stage
from config.testkit import World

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
        steadier = [_score(MUSE, 4, 1, 9, 9, 0.01), _score(SONNET, 4, 2, 1, 0, 0.9)]
        self.assertEqual(decide(steadier)[0], SONNET)
        self.assertIn("repeat-stability", rationale(steadier))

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
        document = score_document(runs, unavailable=False)
        self.assertEqual(document["rationale"], rationale(document["candidates"]))
        self.assertEqual(document["winner"], SONNET)
        self.assertTrue(document["applied"])
        refused = score_document(runs, unavailable=True)
        self.assertFalse(refused["applied"])
        self.assertIsNone(refused["winner"])
        self.assertEqual(refused["reason"], "provider")

    def test_every_integration_has_a_specific_ask(self):
        for key, *_rest in INTEGRATIONS:
            show, specific = questions_for(key)
            self.assertEqual(show, SHOW_DATA)
            self.assertNotEqual(specific, SHOW_DATA)

    def test_model_colors_stay_off_the_health_hues(self):
        for spec in CANDIDATES:
            for color in (spec.light_fill, spec.light_ink, spec.dark_fill, spec.dark_ink):
                for banned in (25, 85, 150):
                    gap = _hue_gap(color, banned)
                    if gap is None:
                        continue
                    self.assertGreater(gap, 20, f"{spec.id} {color} near hue {banned}")
            light_fill, light_ink = _parse_hex(spec.light_fill), _parse_hex(spec.light_ink)
            dark_fill, dark_ink = _parse_hex(spec.dark_fill), _parse_hex(spec.dark_ink)
            self.assertGreaterEqual(contrast(light_ink, light_fill), 4.5)
            self.assertGreaterEqual(contrast(dark_ink, dark_fill), 4.5)
            self.assertGreaterEqual(contrast(_parse_hex("#181819"), light_fill), 4.5)
            self.assertGreaterEqual(contrast(_parse_hex("#f8f6f0"), dark_fill), 4.5)

    def test_the_collector_updates_only_the_tune_columns(self):
        self.assertEqual(INTEGRATION_MODEL_COLUMNS, (
            "bakeoff", "model_override", "tune_due_at", "tune_state", "tuned_at", "tuned_model",
        ))


@override_settings(**HOST)
class ModelRecordTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())

    def setUp(self):
        self.client.force_login(self.world.olive)
        patcher = patch.dict(os.environ, {KEY_ENV: Fernet.generate_key().decode()})
        patcher.start()
        self.addCleanup(patcher.stop)

    def detail(self, key):
        return reverse("console:partner_integration_detail", args=[key])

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

    def test_seed_writes_the_dec22_selections_and_does_not_clobber_them(self):
        override, tuned, state, _bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, SONNET, "tuned"))
        self.assertEqual(self._row("homeassistant")[:3], (None, MUSE, "tuned"))
        self.assertEqual(self._row("square")[:3], (None, None, "never"))
        self.assertEqual(self._row("nodered")[:3], (None, None, "never"))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET model_override = %s, tuned_model = NULL, tune_state = 'never', tuned_at = NULL
                WHERE integration_key = 'plaid'
            """, [MUSE])
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        self.assertEqual(self._row("plaid")[:3], (MUSE, None, "never"))
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)
        self.assertEqual(composer_client.model_for_integration("plaid"), MUSE)
        self.assertEqual(composer_client.model_for_integration("square"), "test/default")
        self.assertEqual(composer_client.model_for_integration(None), "test/default")

    def test_enabling_a_never_tuned_row_queues_and_the_tick_applies_the_winner(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'never', tuned_model = NULL, tuned_at = NULL, model_override = NULL
                WHERE integration_key = 'github'
            """)
        seen = []

        def complete(messages, *, model=None, **kwargs):
            seen.append(model)
            if model == SONNET:
                return Completion(json.dumps(ENRICHED), model, 10, 20, 5, 0.02)
            return Completion(json.dumps({"cannot_answer": "no"}), model, 10, 20, 5, 0.01)

        with patch("apps.moab.composer_client.complete", side_effect=complete) as calls:
            saved = self.client.post(self.detail("github"), {
                "action": "save", "department": "operations", "GITHUB_TOKEN": "fixture-original",
            })
            self.assertEqual(saved.status_code, 302)
            calls.assert_not_called()
        self.assertEqual(self._row("github")[:3], (None, None, "tuning"))
        self.assertEqual(self._row("homeassistant")[:3], (None, MUSE, "tuned"))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET model_override = %s WHERE integration_key = 'github'
            """, [MUSE])
        self.assertEqual(composer_client.model_for_integration("github"), MUSE)
        _stage("github", _github_records())
        reads = (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )
        with reads[0], reads[1], reads[2], patch("apps.moab.composer_client.complete", side_effect=complete):
            claimed = run_queued(connection)
        self.assertEqual(claimed, "github")
        override, tuned, state, bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, SONNET, "tuned"))
        self.assertEqual(bakeoff["status"], "scored")
        self.assertTrue(bakeoff["applied"])
        self.assertEqual(bakeoff["winner"], SONNET)
        self.assertEqual(bakeoff["rationale"], rationale(bakeoff["candidates"]))
        self.assertIn("assisted passes", bakeoff["rationale"])
        self.assertEqual(self._row("render")[1], MUSE)
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)
        self.assertEqual(composer_client.model_for_integration("render"), MUSE)
        self.assertEqual(set(seen), {SONNET, MUSE})
        page = self.client.get(reverse("console:partner_integrations"))
        self.assertContains(page, 'data-model="anthropic/claude-sonnet-4.6"')
        self.assertContains(page, "#E8EAF6")
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, "Tuned")
        self.assertContains(detail, bakeoff["rationale"])
        self.assertContains(detail, "passes")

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
        plaid = html[html.index('id="plaid"'):html.index("</header>", html.index('id="plaid"'))]
        github = html[html.index('id="github"'):html.index("</header>", html.index('id="github"'))]
        self.assertIn("#F3E5F5", plaid)
        self.assertIn("#4A148C", plaid)
        self.assertIn("Muse Wonder", plaid)
        self.assertIn("#E8EAF6", github)
        self.assertNotIn("#F3E5F5", github)
        detail = self.client.get(self.detail("plaid"))
        self.assertContains(detail, "#F3E5F5")
        self.assertContains(detail, 'value="meta/muse-wonder" selected')

    def test_auto_tune_marks_the_row_and_leaves_the_battery_to_the_collector(self):
        with patch("apps.moab.composer_client.complete") as calls:
            saved = self.client.post(self.detail("github"), {"action": "auto_tune"})
        self.assertEqual(saved.status_code, 302)
        calls.assert_not_called()
        override, tuned, state, _bakeoff = self._row("github")
        self.assertEqual((override, tuned, state), (None, SONNET, "tuning"))
        self.assertEqual(composer_client.model_for_integration("github"), SONNET)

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
