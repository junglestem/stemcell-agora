"""The prism collector key becomes grafana, and the staging cut comes off with it."""
import importlib
import json
from datetime import datetime, timezone
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase
from psycopg.types.json import Jsonb

from apps.moab.boards.models import Pin
from apps.moab.models import QueryHistory, SelectedContext
from config.testkit import World

from .test_heartbeat import _ensure_collector_role, _grant_role

WHEN = datetime(2026, 12, 20, 17, 8, tzinfo=timezone.utc)
KRMG_UID = "krmg-localizer"
# The shape the prism poller stored: folder title is the ruler key and the
# Prometheus group file. No airport field was written onto the fact.
LEGACY_RULES = {
    "Rome Airport": [{"name": "PRISM Alerts", "rules": [{
        "grafana_alert": {
            "uid": KRMG_UID, "title": "KRMG localizer", "namespace_uid": "rome-uid", "condition": "C",
        },
    }]}],
}
LEGACY_STATES = {"data": {"groups": [{
    "name": "PRISM Alerts", "file": "Rome Airport",
    "rules": [{"uid": KRMG_UID, "name": "KRMG localizer", "state": "firing", "health": "ok"}],
}]}}
LEGACY_HISTORY = {"data": {"values": [
    [1700000000000], [{"previous": "Normal", "current": "Alerting"}],
]}}

SQL = importlib.import_module("apps.commondata.migrations.0037_grafana_integration").SQL


class GrafanaIntegrationMigrationTests(TestCase):
    def setUp(self):
        # The legacy cutover retargets every FK child. Later schemas seed
        # one capture-state child per integration, including the new key.
        MigrationExecutor(connection).migrate([("commondata", "0046_retire_failure_backoff")])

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
            cursor.execute("SELECT enabled FROM collector_integration WHERE integration_key = 'prism'")
            self.assertEqual(cursor.fetchone(), (False,))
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

    def test_cutover_with_restricted_migrate_and_runtime_roles(self):
        world = World()
        for role in ("grafana_migration_test", "agora_collector"):
            self.assertFalse(_ensure_collector_role(role))

        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM collector_integration WHERE integration_key = 'grafana'")
            cursor.execute("""
                INSERT INTO collector_integration
                    (integration_key, enabled, cadence_seconds, org_node_id, rbac_domain)
                VALUES ('prism', true, 300, %s, 'operations')
            """, [world.north.pk])
            cursor.execute("""
                INSERT INTO collector_secret.oauth_token (integration_key, ciphertext)
                VALUES ('prism', decode('01', 'hex'))
            """)
            cursor.execute("""
                INSERT INTO collector_credential (integration_key, name, ciphertext)
                VALUES ('prism', 'GRAFANA_READ_TOKEN', decode('02', 'hex'))
            """)
            # Replay 0037 under a role that cannot see collector_secret.
            # Later commondata rows have to leave the history too, or Django
            # refuses a migration that is applied before its dependency.
            cursor.execute("""
                DELETE FROM django_migrations
                WHERE app = 'commondata' AND name >= '0037'
            """)
            cursor.execute("GRANT USAGE ON SCHEMA public, moab_local TO grafana_migration_test")
            cursor.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO grafana_migration_test")
            cursor.execute("""
                GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public, moab_local
                TO grafana_migration_test
            """)
            cursor.execute("ALTER TABLE collector_secret.oauth_token OWNER TO grafana_migration_test")
            cursor.execute("REVOKE ALL ON collector_secret.oauth_token FROM grafana_migration_test")
            cursor.execute("SET LOCAL ROLE grafana_migration_test")
            cursor.execute("SELECT has_schema_privilege(current_user, 'collector_secret', 'USAGE')")
            self.assertFalse(cursor.fetchone()[0])
            for _ in range(2):
                call_command("migrate", "commondata", "0037", interactive=False, verbosity=0)
            cursor.execute("RESET ROLE")
            cursor.execute("SELECT integration_key, enabled FROM collector_integration ORDER BY 1")
            self.assertEqual(cursor.fetchall(), [("grafana", True), ("prism", False)])
            cursor.execute("SELECT integration_key FROM collector_secret.oauth_token")
            self.assertEqual(cursor.fetchall(), [("prism",)])
            cursor.execute("""
                SELECT integration_key, name, ciphertext = decode('02', 'hex')
                FROM collector_credential
            """)
            self.assertEqual(cursor.fetchall(), [("grafana", "GRAFANA_READ_TOKEN", True)])
            _grant_role(cursor, "agora_collector", capture_table="collector_integration")

            with patch(
                "apps.commondata.management.commands.retarget_grafana_token.connections",
                {"agora_collector": connection},
            ):
                for _ in range(2):
                    cursor.execute("SET LOCAL ROLE agora_collector")
                    call_command("retarget_grafana_token")
                cursor.execute("RESET ROLE")

            cursor.execute("SELECT integration_key, enabled FROM collector_integration ORDER BY 1")
            self.assertEqual(cursor.fetchall(), [("grafana", True), ("prism", False)])
            cursor.execute("""
                SELECT integration_key, ciphertext = decode('01', 'hex')
                FROM collector_secret.oauth_token
            """)
            self.assertEqual(cursor.fetchall(), [("grafana", True)])

    def test_a_migrated_legacy_fact_keeps_its_airport_on_the_analytics_read(self):
        world = World()
        node = world.north.pk
        facts = (
            ("grafana_rules", "ruler", LEGACY_RULES),
            ("grafana_states", "prometheus", LEGACY_STATES),
            ("grafana_history", f"{KRMG_UID}:0", LEGACY_HISTORY),
        )
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM collector_integration WHERE integration_key = 'grafana'")
            cursor.execute("""
                INSERT INTO collector_integration (
                    integration_key, enabled, cadence_seconds, org_node_id, rbac_domain,
                    credential_env, settings, target_scope
                ) VALUES (
                    'prism', false, 300, %s, 'operations',
                    ARRAY['GRAFANA_READ_TOKEN'],
                    '{"GRAFANA_URL":"https://grafana.example.test"}'::jsonb,
                    '{"project":["Rome Airport/PRISM Alerts"]}'::jsonb
                )
            """, [node])
            for dataset, record, payload in facts:
                cursor.execute("""
                    INSERT INTO facts_endpoint
                        (integration_key, dataset, org_node_id, rbac_domain, category, public)
                    VALUES ('prism', %s, %s, 'operations', 'source', false)
                    RETURNING id
                """, [dataset, node])
                endpoint = cursor.fetchone()[0]
                cursor.execute("""
                    INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                    VALUES (%s, %s, %s, 'settled', %s)
                """, [endpoint, record, WHEN, Jsonb(payload)])
            cursor.execute(SQL)
            cursor.execute("""
                SELECT e.dataset, f.source_record, f.payload
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'grafana'
                ORDER BY e.dataset
            """)
            stored_rows = cursor.fetchall()

        stored = {}
        for dataset, record, payload in stored_rows:
            if isinstance(payload, str):
                payload = json.loads(payload)
            stored.setdefault(dataset, []).append((record, WHEN, WHEN, payload))
        self.assertEqual(set(stored), {"grafana_history", "grafana_rules", "grafana_states"})
        self.assertNotIn("airport", stored["grafana_history"][0][3])
        alert = stored["grafana_rules"][0][3]["Rome Airport"][0]["rules"][0]["grafana_alert"]
        self.assertNotIn("airport", alert)
        self.assertNotIn("airport", stored["grafana_states"][0][3]["data"]["groups"][0]["rules"][0])

        rule = _analytics_read("alert_rule", stored).rows[0]
        state = _analytics_read("alert_state", stored).rows[0]
        history = _analytics_read("alert_history", stored).rows[0]
        self.assertEqual(rule["airport"], "Rome Airport")
        self.assertEqual(rule["title"], "KRMG localizer")
        self.assertEqual(state["airport"], "Rome Airport")
        self.assertEqual(state["name"], "KRMG localizer")
        self.assertEqual(state["group"], "PRISM Alerts")
        self.assertEqual(history["airport"], "Rome Airport")
        self.assertEqual(history["uid"], KRMG_UID)
        self.assertEqual(history["current_state"], "Alerting")
        self.assertEqual(history["source_record"], f"{KRMG_UID}:0")


def _analytics_read(entity, stored):
    from apps.moab.read_models import staged as read_staged
    from apps.moab.scope import Scope

    scope = Scope("owner", frozenset({"devops"}), integration_keys=frozenset({"grafana"}))

    def facts(integration, dataset, domain, grants, fields=None):
        return stored.get(dataset, [])

    with (
        patch.object(read_staged, "connections", {"moab_ro": object()}),
        patch.object(read_staged.shared, "moab_staged_facts", side_effect=facts),
        patch.object(read_staged.shared, "moab_publication", return_value={"cadence_seconds": 300}),
    ):
        return read_staged._read("grafana", entity, scope)
