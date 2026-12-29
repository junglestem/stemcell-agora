"""The tenant owner manages the composer model registry (#394)."""
import json
import re
from importlib.util import find_spec
from io import StringIO
from shutil import which
from unittest import skipUnless
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.access.models import AuditEntry
from apps.core.logo_color import contrast
from apps.moab.integrations.generation import Generation
from apps.moab.model_bakeoff import run_queued
from apps.moab.model_registry import CANDIDATES, PALETTE
from apps.moab.services import choices
from config.testkit import RealCommitTestCase, World, member

SONNET = "anthropic/claude-sonnet-4.6"
MUSE = "meta/muse-wonder"
NEW = "openai/gpt-test"
NEW_LABEL = "OpenAI: GPT Test"
KEY = {"COMPOSER_API_KEY": "test-key", "COMPOSER_BASE_URL": "https://openrouter.ai/api/v1", "COMPOSER_MODEL": ""}


def _body(*extra):
    data = [
        {"id": SONNET, "name": "Anthropic: Claude Sonnet 4.6"},
        {"id": MUSE, "name": "Meta: Muse Wonder"},
        *extra,
    ]
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"data": data}
    return response


def _pair(model_id):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT light_fill, light_ink, dark_fill, dark_ink
            FROM composer_model WHERE model_id = %s
        """, [model_id])
        return cursor.fetchone()


def _selection(key):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT model_override, tuned_model, tune_state
            FROM collector_integration WHERE integration_key = %s
        """, [key])
        return cursor.fetchone()


def _reset_extra_models():
    """Drop models a previous committed browser run left behind."""
    with connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM composer_model WHERE model_id NOT IN (%s, %s)",
            [SONNET, MUSE],
        )


def _store(key, *, override=None, tuned=None):
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE collector_integration
            SET model_override = %s, tuned_model = %s,
                tune_state = CASE WHEN %s IS NULL THEN 'never' ELSE 'tuned' END
            WHERE integration_key = %s
        """, [override, tuned, tuned, key])


@override_settings(**KEY)
class ComposerModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.operator = member(
            cls.world.olive, cls.world.acme, "op@acme.example",
            (cls.world.acme_root, "moab.operator"),
        )
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())
        _reset_extra_models()

    def setUp(self):
        self.url = reverse("console:composer_models")
        self.client.force_login(self.world.olive)
        self.catalog_items = [
            {"id": SONNET, "name": "Anthropic: Claude Sonnet 4.6"},
            {"id": MUSE, "name": "Meta: Muse Wonder"},
            {"id": NEW, "name": NEW_LABEL},
            {"id": "vendor/a", "name": "Model A"},
            {"id": "vendor/b", "name": "Model B"},
            {"id": "vendor/c", "name": "Model C"},
            {"id": "vendor/full", "name": "Model Full"},
        ]
        self.catalog_error = None
        self.catalog_calls = []
        patcher = patch("apps.moab.composer_client.requests.get", side_effect=self._catalog_get)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _catalog_get(self, *args, **kwargs):
        self.catalog_calls.append((args, kwargs))
        if self.catalog_error is not None:
            raise self.catalog_error
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"data": list(self.catalog_items)}
        return response

    def detail(self, key):
        return reverse("console:partner_integration_detail", args=[key])

    def test_the_owner_sees_models_and_a_non_owner_does_not(self):
        page = self.client.get(self.url)
        html = page.content.decode()
        self.assertIn("<title>Models · ", html)
        self.assertIn("<h1>Models</h1>", html)
        self.assertIn('id="composer-models"', html)
        self.assertIn('title="Models" aria-current="page"><span>Models</span>', html)
        self.assertIn('aria-label="Breadcrumb">/ Configure / Models</nav>', html)
        self.assertIn("Models <small>Configure / Models</small>", html)
        self.assertLess(html.index('title="Integrations"'), html.index('title="Models"'))
        self.assertIn("Claude Sonnet 4.6", html)
        self.assertIn("Muse Wonder", html)
        self.assertNotIn("Anthropic: Claude Sonnet 4.6", html)
        self.assertIn('id="add-model"', html)
        self.assertIn(">Add model<", html)
        self.assertIn('id="available-model"', html)
        self.assertNotIn("Model catalog unavailable", html)
        self.client.force_login(self.operator)
        home = self.client.get("/")
        self.assertNotContains(home, self.url)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {"action": "add", "model": NEW}).status_code, 404)

    def test_a_failed_catalog_keeps_the_registry_and_refuses_the_add(self):
        _store("github", tuned=SONNET)
        self.catalog_error = requests.ConnectionError("catalog-boom")
        page = self.client.get(self.url)
        refused = self.client.post(self.url, {"action": "add", "model": NEW})
        html = page.content.decode()
        self.assertContains(page, "Model catalog unavailable")
        self.assertContains(page, "The model catalog is unavailable. Registered models and auto-tune keep working.")
        self.assertNotIn("catalog-boom", html)
        self.assertNotIn('id="add-model"', html)
        self.assertContains(page, "Claude Sonnet 4.6")
        self.assertContains(page, "Muse Wonder")
        self.assertContains(refused, "Model catalog unavailable", status_code=400)
        self.assertNotIn("Model couldn’t be changed", refused.content.decode())
        self.assertEqual(_selection("github"), (None, SONNET, "tuned"))
        self.assertEqual(_pair(SONNET), CANDIDATES[0].pair())
        self.assertEqual(_pair(MUSE), CANDIDATES[1].pair())
        self.assertIsNone(_pair(NEW))

    def test_an_added_model_joins_the_dropdown_and_keeps_other_selections(self):
        _store("github", tuned=SONNET)
        _store("homeassistant", tuned=MUSE)
        _store("plaid", tuned=SONNET)
        self.catalog_items[2] = {"id": NEW, "name": "  OpenAI:   GPT Test  "}
        added = self.client.post(self.url, {"action": "add", "model": NEW})
        args, kwargs = self.catalog_calls[-1]
        self.assertEqual(args[0], f"{settings.COMPOSER_BASE_URL}/models")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertRedirects(added, self.url)
        page = self.client.get(self.url)
        self.assertContains(page, NEW_LABEL)
        self.assertContains(page, f"<code>{NEW}</code>")
        self.assertContains(page, "Unused")
        self.assertContains(page, f'aria-label="Remove {NEW_LABEL}"')
        self.assertEqual(_pair(NEW), PALETTE[2])
        self.assertEqual(_pair(SONNET), CANDIDATES[0].pair())
        self.assertNotEqual(_pair(NEW), CANDIDATES[0].pair())
        self.assertNotEqual(_pair(NEW), CANDIDATES[1].pair())
        ids = [item["id"] for item in choices("")]
        self.assertIn(NEW, ids)
        self.assertEqual(self._row_phrase(page, SONNET), "2 integrations")
        self.assertEqual(self._row_phrase(page, MUSE), "1 integration")
        saved = self.client.post(self.detail("github"), {"action": "set_model", "model": NEW})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(_selection("github")[0], NEW)
        self.assertEqual(_selection("plaid"), (None, SONNET, "tuned"))
        self.assertEqual(_selection("homeassistant"), (None, MUSE, "tuned"))
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, NEW_LABEL)
        again = self.client.post(self.url, {"action": "add", "model": NEW})
        self.assertContains(again, "That model is already registered.", status_code=400)
        missing = self.client.post(self.url, {"action": "add", "model": "not/in-the-catalog"})
        self.assertContains(missing, "Choose a model from the list.", status_code=400)
        self.assertEqual(self.client.post(self.url, {"action": "tune", "model": NEW}).status_code, 404)
        self.assertTrue(AuditEntry.objects.filter(action="composer_model.add", after__model=NEW).exists())

    def test_a_selected_model_cannot_be_removed_until_nothing_resolves_to_it(self):
        self._add(NEW, NEW_LABEL)
        _store("github", override=NEW)
        held = self.client.get(self.url)
        self.assertEqual(self._row_phrase(held, NEW), "1 integration")
        self.assertNotIn(f'aria-label="Remove {NEW_LABEL}"', held.content.decode())
        refused = self.client.post(self.url, {"action": "remove", "model": NEW})
        self.assertContains(refused, "This model is selected by 1 integration.", status_code=400)
        self.assertIsNotNone(_pair(NEW))
        _store("github", tuned=NEW)
        self.assertContains(
            self.client.post(self.url, {"action": "remove", "model": NEW}),
            "This model is selected by 1 integration.", status_code=400,
        )
        _store("github")
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM collector_integration")
            total, = cursor.fetchone()
        with override_settings(COMPOSER_MODEL=NEW):
            fallback = self.client.get(self.url)
            blocked = self.client.post(self.url, {"action": "remove", "model": NEW})
        self.assertEqual(self._row_phrase(fallback, NEW), f"{total} integrations")
        self.assertContains(blocked, f"This model is selected by {total} integrations.", status_code=400)
        pair = _pair(NEW)
        removed = self.client.post(self.url, {"action": "remove", "model": NEW})
        self.assertRedirects(removed, self.url)
        self.assertIsNone(_pair(NEW))
        self.assertNotIn(NEW, [item["id"] for item in choices("")])
        self.assertContains(
            self.client.post(self.url, {"action": "remove", "model": NEW}),
            "That model is not registered.", status_code=400,
        )
        self.assertTrue(AuditEntry.objects.filter(action="composer_model.remove", before__model=NEW).exists())
        undo = self.client.session["composer_model_undo"]["token"]
        self.catalog_error = requests.ConnectionError("catalog-offline")
        restored = self.client.post(self.url, {"action": "undo_remove", "undo": undo})
        self.assertEqual(restored.status_code, 302)
        self.assertEqual(_pair(NEW), pair)

        self.assertEqual(_pair(SONNET), CANDIDATES[0].pair())

    def test_a_freed_color_is_reused_and_the_palette_can_run_out(self):
        self._add("vendor/a", "Model A")
        self._add("vendor/b", "Model B")
        self.assertEqual(_pair("vendor/a"), PALETTE[2])
        self.assertEqual(_pair("vendor/b"), PALETTE[3])
        self.assertRedirects(self.client.post(self.url, {"action": "remove", "model": "vendor/a"}), self.url)
        self._add("vendor/c", "Model C")
        self.assertEqual(_pair("vendor/c"), PALETTE[2])
        with connection.cursor() as cursor:
            for index, pair in enumerate(PALETTE, start=1):
                if pair in (PALETTE[1], PALETTE[2], PALETTE[3]):
                    continue
                cursor.execute("""
                    INSERT INTO composer_model
                        (model_id, label, light_fill, light_ink, dark_fill, dark_ink)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                """, (f"occupied/{index}", f"Occupied {index}", *pair))
        full = self.client.post(self.url, {"action": "add", "model": "vendor/full"})
        self.assertContains(full, "No badge color is left for another model.", status_code=400)
        self.assertIsNone(_pair("vendor/full"))

    def test_an_empty_catalog_says_there_is_nothing_to_add(self):
        self.catalog_items = self.catalog_items[:2]
        page = self.client.get(self.url)
        self.assertContains(page, "Nothing to add")
        self.assertContains(page, "No models are available to add.")
        self.assertNotContains(page, 'id="add-model"')

    def test_an_added_model_joins_the_auto_tune_candidates(self):
        self._add(NEW, NEW_LABEL)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuning', tune_due_at = NULL, model_override = NULL, tuned_model = NULL
                WHERE integration_key = 'github'
            """)

        def generate(*_args, **kwargs):
            if kwargs.get("model") == NEW:
                return Generation(ok=False, assist_applied=False, outcome="unsupported")
            return Generation(
                ok=True, assist_applied=True, queries=("one",),
                datasets={"rows": {"rows": [1]}},
                usage={"calls": 1, "cost": 0.01, "cost_known": True},
            )

        with patch("apps.moab.model_bakeoff._blocker", return_value=None), patch(
            "apps.moab.model_bakeoff.integrations.generate", side_effect=generate,
        ):
            self.assertEqual(run_queued(connection), "github")
        with connection.cursor() as cursor:
            cursor.execute("SELECT tuned_model, tune_state, bakeoff FROM collector_integration WHERE integration_key = 'github'")
            tuned, state, bakeoff = cursor.fetchone()
        if isinstance(bakeoff, str):
            bakeoff = json.loads(bakeoff)
        self.assertEqual((tuned, state), (SONNET, "tuned"))
        labels = [item["label"] for item in bakeoff["candidates"]]
        self.assertEqual(labels, ["Claude Sonnet 4.6", "Muse Wonder", NEW_LABEL])
        self.assertEqual(bakeoff["winner"], SONNET)

    def _add(self, model_id, label):
        if not any(item["id"] == model_id for item in self.catalog_items):
            self.catalog_items.append({"id": model_id, "name": label})
        response = self.client.post(self.url, {"action": "add", "model": model_id})
        self.assertRedirects(response, self.url)

    def _row_phrase(self, page, model_id):
        html = page.content.decode()
        rows = [row for row in re.findall(r"<tr>.*?</tr>", html, re.S) if f'data-model="{model_id}"' in row]
        self.assertEqual(len(rows), 1, model_id)
        cells = re.findall(r"<td>(.*?)</td>", rows[0], re.S)
        self.assertGreaterEqual(len(cells), 3, rows[0])
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cells[2])).strip()


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render these surfaces")
@override_settings(
    ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False, **KEY,
)
class ComposerModelBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_the_owner_adds_selects_tunes_and_removes_a_model(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        _reset_extra_models()
        _store("github", tuned=SONNET)
        _store("plaid", tuned=SONNET)
        _store("homeassistant", tuned=MUSE)
        catalog = _body({"id": NEW, "name": NEW_LABEL})
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        light = tuple(int(part, 16) for part in (PALETTE[2][0][1:3], PALETTE[2][0][3:5], PALETTE[2][0][5:7]))
        dark = tuple(int(part, 16) for part in (PALETTE[2][2][1:3], PALETTE[2][2][3:5], PALETTE[2][2][5:7]))

        def channels(color):
            parts = [int(round(float(part))) for part in re.findall(r"[\d.]+", color)[:3]]
            self.assertEqual(len(parts), 3, color)
            return tuple(parts)

        def paint(page, selector, *neighbors):
            sample = page.locator(selector).evaluate("""(el, neighbors) => {
                const root = el.closest(".app-signed-in");
                const canvas = document.createElement("canvas");
                canvas.width = 1;
                canvas.height = 1;
                const ctx = canvas.getContext("2d");
                const painted = (color) => {
                    ctx.clearRect(0, 0, 1, 1);
                    ctx.fillStyle = "#000";
                    ctx.fillStyle = color;
                    ctx.fillRect(0, 0, 1, 1);
                    const [red, green, blue] = ctx.getImageData(0, 0, 1, 1).data;
                    return `rgb(${red}, ${green}, ${blue})`;
                };
                const model = getComputedStyle(el);
                const row = el.closest("tr");
                const found = {};
                for (const name of neighbors) {
                    const node = name === "title"
                        ? ((el.closest("article, section, main") || document).querySelector("h1, h2"))
                        : (row ? row.querySelector(name) : document.querySelector(name));
                    found[name] = node ? painted(getComputedStyle(node).color) : "";
                }
                const badge = el.closest(".lv-badge");
                return {
                    modelColor: painted(model.color),
                    modelBg: painted(model.backgroundColor),
                    valueColor: badge ? painted(getComputedStyle(badge.querySelector(".lv-badge-value")).color) : "",
                    neighbors: found,
                };
            }""", list(neighbors))
            ratios = {
                "ink": contrast(channels(sample["modelColor"]), channels(sample["modelBg"])),
            }
            self.assertGreaterEqual(ratios["ink"], 4.5, sample)
            for name, color in sample["neighbors"].items():
                self.assertTrue(color, name)
                ratios[name] = contrast(channels(sample["modelBg"]), channels(color))
                self.assertGreaterEqual(ratios[name], 4.5, sample)
            if sample["valueColor"]:
                ratios["value"] = contrast(channels(sample["modelBg"]), channels(sample["valueColor"]))
                self.assertGreaterEqual(ratios["value"], 4.5, sample)
            return channels(sample["modelBg"]), ratios

        def choose(page, trigger, name):
            trigger.click()
            page.locator(".abos-dropdown-menu:not([hidden])").get_by_role("option", name=name, exact=True).click()

        with patch("apps.moab.composer_client.requests.get", return_value=catalog) as get:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=which("google-chrome"),
                    args=["--no-sandbox", "--disable-gpu"],
                )
                try:
                    page = browser.new_page()
                    page.context.add_cookies([{
                        "name": session.key, "value": session.value, "url": self.live_server_url,
                    }])
                    page.goto(self.live_server_url + "/")
                    page.locator("summary.shell-link", has_text="Configure").click()
                    page.locator('a.shell-link[title="Models"]').click()
                    expect(page.locator("h1")).to_have_text("Models")
                    expect(page.locator('#composer-models [data-model="anthropic/claude-sonnet-4.6"]')).to_be_visible()
                    expect(page.locator('#composer-models [data-model="meta/muse-wonder"]')).to_be_visible()
                    page.evaluate("() => window.AgoraTheme.set('light')")
                    self.assertEqual(paint(page, '#composer-models [data-model="anthropic/claude-sonnet-4.6"]', "title", "code")[0], (232, 234, 246))
                    self.assertEqual(paint(page, '#composer-models [data-model="meta/muse-wonder"]', "title", "code")[0], (243, 229, 245))
                    choose(page, page.locator("#add-model .abos-dropdown-trigger"), f"{NEW_LABEL} ({NEW})")
                    page.locator("#add-model button.primary").click()
                    badge = f'#composer-models [data-model="{NEW}"]'
                    expect(page.locator(badge)).to_be_visible()
                    expect(page.locator("#composer-models")).to_contain_text("Unused")
                    self.assertEqual(paint(page, badge, "title", "code")[0], light)
                    page.evaluate("() => window.AgoraTheme.set('dark')")
                    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                    self.assertEqual(paint(page, badge, "title", "code")[0], dark)
                    page.evaluate("() => window.AgoraTheme.set('light')")

                    page.goto(self.live_server_url + reverse("console:partner_integrations"))
                    page.locator("#edit-github").click()
                    sidecar = page.locator("dialog.shell-detail")
                    expect(sidecar).to_be_visible()
                    option = sidecar.locator('select[name="model"] option[value="openai/gpt-test"]')
                    expect(option).to_have_text(NEW_LABEL)
                    choose(page, sidecar.locator('abos-dropdown:has(select[name="model"]) .abos-dropdown-trigger'), NEW_LABEL)
                    sidecar.get_by_role("button", name="Set model").click()
                    expect(sidecar.locator(f'[aria-label="API | — | {NEW_LABEL}"]')).to_be_visible()
                    self.assertEqual(paint(page, "#shell-detail .lv-badge-model", "title")[0], light)
                    page.evaluate("() => window.AgoraTheme.set('dark')")
                    self.assertEqual(paint(page, "#shell-detail .lv-badge-model", "title")[0], dark)
                    page.evaluate("() => window.AgoraTheme.set('light')")
                    sidecar.get_by_role("button", name="Auto-tune").click()
                    expect(sidecar.locator("#tune-state")).to_contain_text("Tuning")
                finally:
                    browser.close()

            self.assertTrue(any(
                call.args and str(call.args[0]).endswith("/models")
                and call.kwargs.get("headers", {}).get("Authorization") == "Bearer test-key"
                and call.kwargs.get("allow_redirects") is False
                for call in get.call_args_list
            ))

            def generate(*_args, **kwargs):
                if kwargs.get("model") == NEW:
                    return Generation(ok=False, assist_applied=False, outcome="unsupported")
                return Generation(
                    ok=True, assist_applied=True, queries=("one",),
                    datasets={"rows": {"rows": [1]}},
                    usage={"calls": 1, "cost": 0.01, "cost_known": True},
                )

            with patch("apps.moab.model_bakeoff._blocker", return_value=None), patch(
                "apps.moab.model_bakeoff.integrations.generate", side_effect=generate,
            ):
                self.assertEqual(run_queued(connection), "github")

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=which("google-chrome"),
                    args=["--no-sandbox", "--disable-gpu"],
                )
                try:
                    page = browser.new_page()
                    page.context.add_cookies([{
                        "name": session.key, "value": session.value, "url": self.live_server_url,
                    }])
                    page.goto(self.live_server_url + reverse("console:partner_integrations"))
                    expect(page.locator(f'#plaid [aria-label$="| {CANDIDATES[0].label}"]')).to_be_visible()
                    expect(page.locator(f'#homeassistant [aria-label$="| {CANDIDATES[1].label}"]')).to_be_visible()
                    page.locator("#edit-github").click()
                    sidecar = page.locator("dialog.shell-detail")
                    expect(sidecar.locator("#bakeoff-scores")).to_contain_text(NEW_LABEL)
                    expect(sidecar.locator("#bakeoff-scores")).to_contain_text("Claude Sonnet 4.6")
                    expect(sidecar.locator("#bakeoff-scores")).to_contain_text("Muse Wonder")
                    expect(sidecar.locator(f'[aria-label$="| {CANDIDATES[0].label}"]')).to_be_visible()
                    page.goto(self.live_server_url + reverse("console:composer_models"))
                    expect(page.get_by_role("button", name=f"Remove {NEW_LABEL}")).to_be_visible()
                    page.get_by_role("button", name=f"Remove {NEW_LABEL}").click()
                    expect(page.locator(f'#composer-models [data-model="{NEW}"]')).to_have_count(0)
                    expect(page.locator('#composer-models [data-model="anthropic/claude-sonnet-4.6"]')).to_be_visible()
                    expect(page.locator('#composer-models [data-model="meta/muse-wonder"]')).to_be_visible()
                    choose(page, page.locator("#add-model .abos-dropdown-trigger"), f"{NEW_LABEL} ({NEW})")
                    expect(page.locator("#add-model .abos-dropdown-value")).to_have_text(f"{NEW_LABEL} ({NEW})")
                    page.goto(self.live_server_url + reverse("console:partner_integrations"))
                    page.locator("#edit-github").click()
                    sidecar = page.locator("dialog.shell-detail")
                    expect(sidecar.locator(f'select[name="model"] option[value="{NEW}"]')).to_have_count(0)
                    expect(sidecar.locator('select[name="model"] option[value="anthropic/claude-sonnet-4.6"]')).to_have_count(1)
                    expect(sidecar.locator('select[name="model"] option[value="meta/muse-wonder"]')).to_have_count(1)
                finally:
                    browser.close()
