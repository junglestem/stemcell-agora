import json
from dataclasses import replace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.moab import integrations
from apps.moab.composer_client import Completion
from apps.moab.scope import Scope


class HomeAssistantComposerTests(SimpleTestCase):
    def test_show_devices_composes_on_the_first_reply(self):
        for policy in (None, "Build a concise dashboard from the user's query."):
            with self.subTest(smart_board=policy is not None):
                self._assert_devices_compose(policy)

    def _assert_devices_compose(self, policy):
        scope = Scope("owner", frozenset({"devops"}))
        rows = [{"entity_id": "light.office", "name": "Office light", "state": "on"}]
        reader = Mock(return_value=integrations.EntityRead(rows, None))
        integration = replace(integrations.get("homeassistant"), read=reader, can_read=None)

        def complete(messages):
            # Model the observed schema mistake unless the prompt explains the device representation.
            self.assertEqual(messages[1]["content"], "Show devices")
            entity = "state" if "Device-related readings are represented by state rows" in messages[0]["content"] else "device"
            return Completion(json.dumps({
                "interpretation": "Home Assistant device-related entities and their current states.",
                "queries": [{"id": "devices", "entity": entity, "select": ["entity_id", "name", "state"]}],
                "lang": 'root = Stack([t, d])\nt = SectionTitle("Devices")\nd = DataTable("Devices", "devices", ["entity_id", "name", "state"])',
            }), "test/model", 0, 0, 0, None)

        with (
            patch.object(integrations, "get", return_value=integration),
            patch("apps.moab.composer_client.configured", return_value=True),
            patch("apps.moab.composer_client.complete", side_effect=complete) as model,
        ):
            answer = integrations.generate("Show devices", "homeassistant", scope, policy=policy)

        self.assertTrue(answer.ok, answer.refusal)
        reader.assert_called_once_with("state", scope)
        self.assertEqual(answer.datasets["devices"]["rows"], rows)
        if policy is None:
            model.assert_called_once()
            system = model.call_args.args[0][0]["content"]
            self.assertIn("Follow the user's query literally", system)
            self.assertNotIn("Build a concise dashboard", system)
            return
        self.assertEqual(model.call_count, 2)
        first, second = (call.args[0][0]["content"] for call in model.call_args_list)
        self.assertIn("Follow the user's query literally", first)
        self.assertNotIn(policy, first)
        self.assertIn("Follow the user's query literally", second)
        self.assertIn(policy, second)
        self.assertEqual(model.call_args_list[0].args[0][1]["content"], "Show devices")
        self.assertEqual(model.call_args_list[1].args[0][1]["content"], "Show devices")
