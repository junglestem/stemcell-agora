"""The prism collector key becomes grafana, and the staging cut comes off with it."""
import importlib
import json

from django.db import connection
from django.test import TestCase

from apps.moab.boards.models import Pin
from apps.moab.models import QueryHistory, SelectedContext
from config.testkit import World

SQL = importlib.import_module("apps.commondata.migrations.0037_grafana_integration").SQL


class GrafanaIntegrationMigrationTests(TestCase):
    def test_prism_row_children_and_shell_pins_become_grafana(self):
        world = World()
        node = world.north.pk
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM collector_integration WHERE integration_key = 'grafana'")
            cursor.execute("""
                INSERT INTO collector_integration (
                    integration_key, enabled, cadence_seconds, org_node_id, rbac_domain,
                    credential_env, settings, target_scope
                ) VALUES (
                    'prism', false, 300, %s, 'operations',
                    ARRAY['INFLUX_PRISM_READ_TOKEN', 'GRAFANA_READ_TOKEN'],
                    '{"INFLUX_URL":"https://influx.example.test","GRAFANA_URL":"https://grafana.example.test"}'::jsonb,
                    '{"project":["Home/PRISM Alerts","stemcell-moab-prism"]}'::jsonb
                )
            """, [node])
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('prism', 'grafana_rules', %s, 'operations', 'source', false)
            """, [node])
            cursor.execute("INSERT INTO collector_state (integration_key) VALUES ('prism')")
        Pin.objects.create(
            title="Airport alerts", kind=Pin.INTEGRATION, owner_sub="viewer",
            sources=["prism", "github"],
            spec={"integration": "prism", "integrations": ["prism", "github"], "queries": [], "summary": ""},
        )
        QueryHistory.objects.create(owner_sub="both", source="prism", questions=["old"])
        QueryHistory.objects.create(owner_sub="both", source="grafana", questions=["kept"])
        QueryHistory.objects.create(owner_sub="solo", source="prism", questions=["only"])
        SelectedContext.objects.create(owner_sub="viewer", sources=["prism", "github"])

        with connection.cursor() as cursor:
            cursor.execute(SQL)
            cursor.execute(SQL)
            cursor.execute("""
                SELECT credential_env, settings, target_scope
                FROM collector_integration WHERE integration_key = 'grafana'
            """)
            credential_env, settings, scope = cursor.fetchone()
            cursor.execute("SELECT count(*) FROM collector_integration WHERE integration_key = 'prism'")
            self.assertEqual(cursor.fetchone()[0], 0)
            cursor.execute("SELECT integration_key FROM facts_endpoint")
            self.assertEqual(cursor.fetchall(), [("grafana",)])
            cursor.execute("SELECT integration_key FROM collector_state")
            self.assertEqual(cursor.fetchall(), [("grafana",)])

        self.assertEqual(list(credential_env), ["GRAFANA_READ_TOKEN"])
        if isinstance(settings, str):
            settings = json.loads(settings)
        if isinstance(scope, str):
            scope = json.loads(scope)
        self.assertEqual(settings, {"GRAFANA_URL": "https://grafana.example.test"})
        self.assertEqual(scope, {})
        pin = Pin.objects.get()
        self.assertEqual(pin.sources, ["grafana", "github"])
        self.assertEqual(pin.spec["integration"], "grafana")
        self.assertEqual(pin.spec["integrations"], ["grafana", "github"])
        self.assertEqual(
            list(QueryHistory.objects.filter(owner_sub="both").values_list("source", "questions")),
            [("grafana", ["kept"])],
        )
        self.assertEqual(QueryHistory.objects.get(owner_sub="solo").source, "grafana")
        self.assertEqual(SelectedContext.objects.get().sources, ["grafana", "github"])
