"""A question uses the stored model. A test that cannot read the record uses the global default."""
from dataclasses import replace
from unittest.mock import Mock, patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from apps.moab import composer_client, integrations
from apps.moab.scope import Scope


@override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/default")
class ComposerModelTests(SimpleTestCase):
    def test_there_is_no_second_settings_map(self):
        self.assertFalse(hasattr(settings, "COMPOSER_MODELS_BY_INTEGRATION"))

    def test_a_forbidden_read_uses_the_global_default(self):
        for key in ("plaid", "render", "square", "github"):
            with self.subTest(integration=key):
                self.assertEqual(composer_client.model_for_integration(key), "test/default")
        self.assertEqual(composer_client.model_for_integration(None), "test/default")

    def test_generation_sends_the_global_default_when_the_record_cannot_be_read(self):
        scope = Scope("owner", frozenset({"finance", "devops"}))
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": '{"cannot_answer": "Fixture refusal."}'}}],
        }
        for key in ("plaid", "render", "square"):
            integration = replace(integrations.get(key), can_read=None)
            for policy in (None, "Use a count where supported."):
                with self.subTest(integration=key, policy=policy), patch(
                    "apps.moab.integrations.get", return_value=integration,
                ), patch("apps.moab.composer_client.requests.post", return_value=response) as post:
                    result = integrations.generate("Show data", key, scope, policy=policy)
                    self.assertEqual(result.refusal, "Fixture refusal.")
                    post.assert_called_once()
                    self.assertEqual(post.call_args.kwargs["json"]["model"], "test/default")
