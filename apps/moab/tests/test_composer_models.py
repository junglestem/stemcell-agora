from dataclasses import replace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from apps.moab import composer_client, integrations
from apps.moab.scope import Scope


@override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/default")
class ComposerModelTests(SimpleTestCase):
    def test_measured_selections_take_precedence_over_the_default(self):
        winners = {
            "anthropic/claude-sonnet-4.6": ("github", "godaddy", "plaid", "prism", "proxmox", "quickbooks", "unifi_home", "websites"),
            "meta/muse-wonder": ("homeassistant", "porkbun", "render"),
            "test/default": ("square", "unmapped"),
        }
        for expected, keys in winners.items():
            for key in keys:
                with self.subTest(integration=key):
                    self.assertEqual(composer_client.model_for_integration(key), expected)

    def test_generation_sends_the_selected_model_in_both_modes(self):
        scope = Scope("owner", frozenset({"finance", "devops"}))
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": '{"cannot_answer": "Fixture refusal."}'}}],
        }
        for key, expected in (
            ("plaid", "anthropic/claude-sonnet-4.6"),
            ("render", "meta/muse-wonder"),
            ("square", "test/default"),
        ):
            integration = replace(integrations.get(key), can_read=None)
            for policy in (None, "Use a count where supported."):
                with self.subTest(integration=key, policy=policy), patch(
                    "apps.moab.integrations.get", return_value=integration,
                ), patch("apps.moab.composer_client.requests.post", return_value=response) as post:
                    result = integrations.generate("Show data", key, scope, policy=policy)
                    self.assertEqual(result.refusal, "Fixture refusal.")
                    post.assert_called_once()
                    self.assertEqual(post.call_args.kwargs["json"]["model"], expected)
