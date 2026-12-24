"""The registry is the only list of model names a badge can show."""
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase, override_settings

from apps.moab.composer_client import list_models
from apps.moab.model_registry import CANDIDATES, NEUTRAL, appearance, model_label_sizers

CATALOG = {"COMPOSER_API_KEY": "test-key", "COMPOSER_BASE_URL": "https://openrouter.ai/api/v1"}


class ModelBadgeWidthTests(SimpleTestCase):
    def test_paint_carries_every_registered_name(self):
        labels = tuple(spec.label for spec in CANDIDATES)
        self.assertEqual(model_label_sizers(), labels)
        self.assertEqual(appearance("meta/muse-wonder")["sizers"], labels)
        self.assertEqual(appearance("anthropic/claude-sonnet-4.6")["sizers"], labels)
        self.assertEqual(NEUTRAL.paint()["sizers"], labels)
        self.assertEqual(appearance("not-a-model")["sizers"], labels)


def _response(body):
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = body
    return response


class CatalogTests(SimpleTestCase):
    @override_settings(COMPOSER_API_KEY="", COMPOSER_BASE_URL="https://openrouter.ai/api/v1")
    def test_a_missing_key_does_not_call_the_catalog(self):
        with patch("apps.moab.composer_client.requests.get") as get:
            self.assertIsNone(list_models())
        get.assert_not_called()

    @override_settings(**CATALOG)
    def test_the_catalog_uses_the_composer_key_and_skips_a_redirect(self):
        body = {"data": [
            {"id": "  meta/muse-wonder  ", "name": "  Muse   Wonder  "},
            {"id": "anthropic/claude-sonnet-4.6", "name": "Claude Sonnet 4.6"},
            {"id": "anthropic/claude-sonnet-4.6", "name": "duplicate"},
            {"id": "bad\nid", "name": "Broken"},
            {"id": "", "name": "Blank"},
            {"id": "x" * 201, "name": "Too long"},
            "nope",
            {"id": 3, "name": "Not a string"},
            {"name": "Missing id"},
            {"id": "openai/gpt-test", "name": " "},
            {"id": "vendor/zeta", "name": "Zeta " + ("n" * 90)},
        ]}
        with patch("apps.moab.composer_client.requests.get", return_value=_response(body)) as get:
            listed = list_models()
        self.assertEqual(get.call_args.args, ("https://openrouter.ai/api/v1/models",))
        self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": "Bearer test-key"})
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(get.call_args.kwargs["timeout"], 10)
        self.assertEqual(listed, (
            {"id": "anthropic/claude-sonnet-4.6", "label": "Claude Sonnet 4.6"},
            {"id": "meta/muse-wonder", "label": "Muse Wonder"},
            {"id": "openai/gpt-test", "label": "openai/gpt-test"},
            {"id": "vendor/zeta", "label": ("Zeta " + ("n" * 90))[:80].rstrip()},
        ))

    @override_settings(**CATALOG)
    def test_a_catalog_that_does_not_answer_is_unavailable(self):
        refused = Mock()
        refused.raise_for_status.side_effect = requests.HTTPError("401")
        with patch("apps.moab.composer_client.requests.get", return_value=refused):
            self.assertIsNone(list_models())
        with patch("apps.moab.composer_client.requests.get", side_effect=requests.ConnectionError("down")):
            self.assertIsNone(list_models())
        with patch("apps.moab.composer_client.requests.get", return_value=_response("not-a-catalog")):
            self.assertIsNone(list_models())
        with patch("apps.moab.composer_client.requests.get", return_value=_response({"data": []})):
            self.assertEqual(list_models(), ())
