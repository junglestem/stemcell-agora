"""Production-volume staged reads must complete inside moab_ro's statement timeout (#193).

PR #178 verified Ask reads against a handful of staged rows. Live Home Assistant history is
hundreds of thousands of settled facts; DISTINCT ON over v_shared_facts times out. This test
seeds that shape and asserts the current-pointer read returns on time — and that the pre-fix
history scan does not.

CI note: do not EXPLAIN ANALYZE the history DISTINCT ON with payloads. On head d46159b that
sort spilled to pgsql_tmp, hit DiskFull, and took Postgres into recovery (77 cascaded errors).
"""
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, transaction
from django.db.utils import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.commondata import services as shared
from apps.moab import document_views, integrations
from apps.moab.read_models import staged
from config.testkit import World

HOST = "moab.ci.jstem.io"

# Hundreds of thousands of settled rows across integrations — production-shaped, not a handful.
# Keep payloads tiny so the CI Postgres disk can hold the seed without a temp-sort DiskFull.
HA_ENTITIES = 500
HA_HISTORY = 500  # 250_000 homeassistant.state rows
OTHER_ENTITIES = 250
OTHER_HISTORY = 200  # 50_000 unifi_home.device rows → 300_000 total


@override_settings(MOAB_HOST=HOST, ALLOWED_HOSTS=[HOST])
class StagedReadVolumeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())
        cls._seed_volume()

    @classmethod
    def _seed_volume(cls):
        now = timezone.now()
        root = cls.world.acme_root.pk
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES
                    ('homeassistant', 'state', %s, 'operations', 'source', false),
                    ('unifi_home', 'device', %s, 'operations', 'source', false)
                ON CONFLICT (integration_key, dataset, org_node_id, rbac_domain)
                DO UPDATE SET public = EXCLUDED.public
                RETURNING id, integration_key
            """, [root, root])
            endpoints = {key: endpoint for endpoint, key in cursor.fetchall()}
            cursor.execute(
                "DELETE FROM facts_fact WHERE endpoint_id = ANY(%s)",
                [[endpoints["homeassistant"], endpoints["unifi_home"]]],
            )
            cursor.execute("ALTER TABLE facts_fact DISABLE TRIGGER facts_fact_point_current")
            try:
                # History without firing the pointer trigger on every row. Tiny payloads.
                cursor.execute("""
                    INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                    SELECT %s,
                           'entity.' || entity,
                           %s - ((obs * 60) || ' seconds')::interval,
                           'settled',
                           jsonb_build_object(
                               'entity_id', 'entity.' || entity,
                               'state', CASE WHEN obs = 1 THEN 'on' ELSE 'off' END,
                               'attributes', jsonb_build_object('friendly_name', 'E' || entity)
                           )
                    FROM generate_series(1, %s) AS entity
                    CROSS JOIN generate_series(1, %s) AS obs
                """, [endpoints["homeassistant"], now, HA_ENTITIES, HA_HISTORY])
                cursor.execute("""
                    INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                    SELECT %s,
                           'device.' || entity,
                           %s - ((obs * 60) || ' seconds')::interval,
                           'settled',
                           jsonb_build_object(
                               'id', 'device.' || entity,
                               'name', 'D' || entity,
                               'model', 'U6',
                               'state', CASE WHEN obs = 1 THEN 'online' ELSE 'offline' END
                           )
                    FROM generate_series(1, %s) AS entity
                    CROSS JOIN generate_series(1, %s) AS obs
                """, [endpoints["unifi_home"], now, OTHER_ENTITIES, OTHER_HISTORY])
                cursor.execute("""
                    INSERT INTO facts_record_current (endpoint_id, source_record, fact_id)
                    SELECT DISTINCT ON (endpoint_id, source_record) endpoint_id, source_record, id
                    FROM facts_fact
                    WHERE endpoint_id = ANY(%s)
                      AND state = 'settled'
                    ORDER BY endpoint_id, source_record, observed_at DESC, id DESC
                """, [[endpoints["homeassistant"], endpoints["unifi_home"]]])
            finally:
                cursor.execute("ALTER TABLE facts_fact ENABLE TRIGGER facts_fact_point_current")
            cursor.execute("""
                SELECT e.integration_key, e.dataset, count(*)
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key IN ('homeassistant', 'unifi_home')
                GROUP BY e.integration_key, e.dataset
                ORDER BY 1, 2
            """)
            counts = {(key, dataset): n for key, dataset, n in cursor.fetchall()}
        assert counts[("homeassistant", "state")] == HA_ENTITIES * HA_HISTORY
        assert counts[("unifi_home", "device")] == OTHER_ENTITIES * OTHER_HISTORY

    def _patched(self):
        return (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )

    def test_volume_seed_is_production_shaped(self):
        total = HA_ENTITIES * HA_HISTORY + OTHER_ENTITIES * OTHER_HISTORY
        self.assertGreaterEqual(total, 300_000)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM facts_record_current")
            # One pointer per live source record, not per history row.
            self.assertEqual(cursor.fetchone()[0], HA_ENTITIES + OTHER_ENTITIES)

    def test_current_pointer_read_completes_on_production_volume(self):
        # _patched maps moab_ro onto Django's default test connection, which does
        # not carry the role's statement_timeout. Apply the live 15s budget inside
        # the production read transaction so a 16s overrun fails here the same way
        # it fails in production.
        real_bind = shared.bind_fact_grants

        def bind_under_moab_ro_timeout(cursor, claims):
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            return real_bind(cursor, claims)

        with (
            self._patched()[0],
            self._patched()[1],
            self._patched()[2],
            patch.object(shared, "bind_fact_grants", side_effect=bind_under_moab_ro_timeout),
        ):
            scope = document_views.scope_for(self.world.olive)
            result = integrations.get("homeassistant").read("state", scope)
        self.assertEqual(len(result.rows), HA_ENTITIES)
        self.assertEqual(result.source["outcome"], "matched")
        self.assertEqual(result.source["ref"], "homeassistant.state")
        # Latest observation per entity used state 'on' (obs = 1 is newest).
        self.assertTrue(all(row["state"] == "on" for row in result.rows))
        sample = next(row for row in result.rows if row["source_record"] == "entity.1")
        self.assertEqual(sample["name"], "E1")

    def test_pre_fix_history_scan_fails_the_moab_ro_timeout_on_this_volume(self):
        """The #178 DISTINCT ON over v_shared_facts must not clear this volume bar.

        Live production canceled the same shape at moab_ro's 15s statement_timeout. CI hosts
        can be faster than Render, so this uses a tight local budget that the history scan
        still misses, while the current-pointer read above stays inside 15s.

        Selects only id (same DISTINCT ON order as the pre-fix read) so the timeout proof
        does not spill a payload sort into pgsql_tmp on the CI disk.
        """
        nodes = [self.world.acme_root.pk]
        old_sql = """
            SELECT DISTINCT ON (endpoint_id, source_record) id
            FROM public.v_shared_facts
            WHERE integration_key = %s AND dataset = %s
              AND org_node_id = ANY(%s::uuid[])
            ORDER BY endpoint_id, source_record, observed_at DESC, id DESC
        """
        with self.assertRaises(OperationalError) as raised:
            with transaction.atomic(), connection.cursor() as cursor:
                shared.bind_fact_grants(cursor, {"operations": {"read": [str(nodes[0])]}})
                cursor.execute("SET LOCAL statement_timeout = '50ms'")
                cursor.execute(old_sql, ("homeassistant", "state", nodes))
                cursor.fetchall()
        self.assertIn("statement timeout", str(raised.exception).lower())
        with transaction.atomic(), connection.cursor() as cursor:
            shared.bind_fact_grants(cursor, {"operations": {"read": [str(nodes[0])]}})
            # Planner-only: no ANALYZE, no temp spill. Confirms the old path still targets
            # the full history relation rather than the current-pointer view.
            cursor.execute("""
                EXPLAIN (FORMAT JSON)
                SELECT DISTINCT ON (endpoint_id, source_record)
                       source_record, observed_at, staged_at, payload, rbac_domain
                FROM public.v_shared_facts
                WHERE integration_key = %s AND dataset = %s
                  AND org_node_id = ANY(%s::uuid[])
                ORDER BY endpoint_id, source_record, observed_at DESC, id DESC
            """, ("homeassistant", "state", nodes))
            plan_text = str(cursor.fetchone()[0])
            self.assertIn("v_shared_facts", plan_text)
            self.assertNotIn("v_shared_current_facts", plan_text)
            cursor.execute("""
                SELECT source_record FROM public.v_shared_current_facts
                WHERE integration_key = %s AND dataset = %s
                  AND org_node_id = ANY(%s::uuid[])
            """, ("homeassistant", "state", nodes))
            self.assertEqual(len(cursor.fetchall()), HA_ENTITIES)
