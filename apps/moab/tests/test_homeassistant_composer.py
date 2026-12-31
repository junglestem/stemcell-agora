import json
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.moab import integrations
from apps.moab.composer_client import Completion
from apps.moab.integrations.prompt import ASSIST_DIVIDER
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
        integration = replace(integrations.get("homeassistant"), read=reader, read_query=None, can_read=None)

        def complete(messages, **kwargs):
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
        model.assert_called_once()
        system = model.call_args.args[0][0]["content"]
        self.assertEqual(model.call_args.args[0][1]["content"], "Show devices")
        if policy is None:
            self.assertIn("Follow the user's query literally", system)
            self.assertNotIn("Build a concise dashboard", system)
            self.assertNotIn("nice-to-have, best-effort expansion", system)
            return
        self.assertLess(system.index("Show devices"), system.index(ASSIST_DIVIDER))
        self.assertLess(system.index(ASSIST_DIVIDER), system.index(policy))


class HomeAssistantLogbookReadTests(SimpleTestCase):
    def test_logbook_projects_normalized_staged_rows(self):
        scope = Scope("owner", frozenset({"devops"}))
        observed_at = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        payloads = [
            {"entity_id": "light.office", "name": "Office light", "state": "on",
             "when": "2026-12-30T11:58:00+00:00"},
            {"entity_id": "sensor.office_temperature", "name": "Office temperature", "state": "21.5",
             "when": "2026-12-30T11:59:00+00:00"},
        ]
        records = [(str(i), observed_at, observed_at, payload) for i, payload in enumerate(payloads)]

        with (
            patch("apps.moab.read_models.staged._readable", return_value=True),
            patch("apps.moab.read_models.staged._stored", return_value=records) as stored,
            patch("apps.moab.read_models.staged.shared.moab_publication",
                  return_value={"cadence_seconds": 300}),
        ):
            result = integrations.get("homeassistant").read("logbook", scope)

        stored.assert_called_once_with("homeassistant", "logbook", scope, ["entity_id", "name", "state", "when"])
        self.assertEqual(result.rows, [
            {"source_record": str(i), **payload} for i, payload in enumerate(payloads)
        ])
