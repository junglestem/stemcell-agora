"""Production-volume staged reads must complete inside moab_ro's statement timeout (#193).

PR #178 verified Ask reads against a handful of staged rows. Live Home Assistant history is
hundreds of thousands of settled facts; DISTINCT ON over v_shared_facts times out. This test
seeds that shape and asserts the current-pointer read returns on time — and that the pre-fix
history scan does not.

The completion read uses a second database login, role moab_ro, with that role's configured
statement_timeout of 15s. Django's TestCase transaction would hide the fixture from that
login, so this class commits the fixture (TransactionTestCase) and does not map moab_ro onto
the default connection.

CI note: do not EXPLAIN ANALYZE the history DISTINCT ON with payloads. On head d46159b that
sort spilled to pgsql_tmp, hit DiskFull, and took Postgres into recovery (77 cascaded errors).
"""
from io import StringIO

from django.conf import settings
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.utils import OperationalError
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from psycopg import sql

from apps.commondata import services as shared
from apps.moab import document_views, integrations
from config.testkit import RealCommitTestCase, World

HOST = "moab.ci.jstem.io"
# Test-only login password. Not a deployment secret. Restored or dropped in cleanup.
MOAB_RO_PASSWORD = "volume-moab-ro-test"

# Hundreds of thousands of settled rows across integrations — production-shaped, not a handful.
# Keep payloads tiny so the CI Postgres disk can hold the seed without a temp-sort DiskFull.
HA_ENTITIES = 500
HA_HISTORY = 500  # 250_000 homeassistant.state rows
OTHER_ENTITIES = 250
OTHER_HISTORY = 200  # 50_000 unifi_home.device rows → 300_000 total


@override_settings(MOAB_HOST=HOST, ALLOWED_HOSTS=[HOST])
class StagedReadVolumeTests(RealCommitTestCase):
    @classmethod
    def ensure_connection_patch_method(cls):
        # The alias is registered after the suite's database list is fixed, so the
        # test runner never treats moab_ro as a second database to create. Allow
        # that login through the per-test connection gate.
        real_ensure_connection = BaseDatabaseWrapper.ensure_connection
        parent = super().ensure_connection_patch_method()

        def patched_ensure_connection(self, *args, **kwargs):
            if self.alias == "moab_ro":
                return real_ensure_connection(self, *args, **kwargs)
            return parent(self, *args, **kwargs)

        return patched_ensure_connection

    @classmethod
    def setUpClass(cls):
        cls._cleaned = False
        cls._alias_installed = False
        cls._created_role = False
        cls._previous_password = None
        cls._restore_password = False
        cls._extra_revokes = []
        super().setUpClass()
        try:
            cls._install_moab_ro_connection()
            cls._provision_moab_ro_role()
            cls.world = World()
            call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())
            cls._seed_volume()
        except Exception:
            cls._cleanup_volume_database()
            raise
        cls.addClassCleanup(cls._cleanup_volume_database)

    def _fixture_teardown(self):
        # One committed 300k fixture for every test in this class. Flushing here would
        # drop it between tests. Cleanup truncates once, with the append-only guards off.
        return

    @classmethod
    def _install_moab_ro_connection(cls):
        """Register a real moab_ro login against this test database, if the suite has none."""
        if "moab_ro" in connections.settings:
            return
        base = connections["default"].settings_dict
        entry = {
            "ENGINE": base["ENGINE"],
            "NAME": base["NAME"],
            "USER": "moab_ro",
            "PASSWORD": MOAB_RO_PASSWORD,
            "HOST": base["HOST"],
            "PORT": base["PORT"],
            "ATOMIC_REQUESTS": False,
            "AUTOCOMMIT": True,
            "CONN_MAX_AGE": 0,
            "CONN_HEALTH_CHECKS": False,
            "OPTIONS": dict(base.get("OPTIONS") or {}),
            "TIME_ZONE": base.get("TIME_ZONE"),
            "TEST": {
                "CHARSET": None,
                "COLLATION": None,
                "MIGRATE": False,
                "MIRROR": "default",
                "NAME": None,
            },
        }
        settings.DATABASES["moab_ro"] = entry
        if connections.settings is not settings.DATABASES:
            connections.settings["moab_ro"] = entry
        cls._alias_installed = True

    @classmethod
    def _provision_moab_ro_role(cls):
        """Login as moab_ro so role defaults (15s statement_timeout, read-only) apply at connect."""
        password = connections.settings["moab_ro"]["PASSWORD"]
        with connection.cursor() as cursor:
            if connection.in_atomic_block or not connection.get_autocommit():
                raise RuntimeError("moab_ro provisioning must run with autocommit, outside a transaction")
            cursor.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", ["moab_ro"])
            row = cursor.fetchone()
            if row is None:
                cursor.execute(
                    "CREATE ROLE moab_ro LOGIN PASSWORD %s "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS",
                    [password],
                )
                # Same session defaults provision_db_roles applies to moab_ro. They take effect
                # at login, which is what the completion read must observe.
                cursor.execute(
                    "ALTER ROLE moab_ro SET search_path = public, operational, financial, people"
                )
                cursor.execute("ALTER ROLE moab_ro SET default_transaction_read_only = on")
                cursor.execute("ALTER ROLE moab_ro SET lock_timeout = '2s'")
                cursor.execute("ALTER ROLE moab_ro SET statement_timeout = '15s'")
                cursor.execute("ALTER ROLE moab_ro SET idle_in_transaction_session_timeout = '15s'")
                cls._created_role = True
            elif cls._alias_installed:
                # A cluster that already has moab_ro keeps its password hash and its
                # configured statement_timeout. Swap the password only for this class.
                cls._previous_password = row[0]
                cls._restore_password = True
                cursor.execute("ALTER ROLE moab_ro PASSWORD %s", [password])
            database = connection.settings_dict["NAME"]
            cls._grant_if_missing(
                cursor,
                "SELECT has_database_privilege('moab_ro', %s, 'CONNECT')",
                [database],
                sql.SQL("GRANT CONNECT ON DATABASE {} TO moab_ro").format(sql.Identifier(database)),
                sql.SQL("REVOKE CONNECT ON DATABASE {} FROM moab_ro").format(sql.Identifier(database)),
            )
            cls._grant_if_missing(
                cursor,
                "SELECT has_schema_privilege('moab_ro', 'public', 'USAGE')",
                [],
                "GRANT USAGE ON SCHEMA public TO moab_ro",
                "REVOKE USAGE ON SCHEMA public FROM moab_ro",
            )
            # Production apply_grants gives moab_ro SELECT on the current-facts view only.
            # The unit-test database has not run that provisioner.
            cls._grant_if_missing(
                cursor,
                "SELECT has_table_privilege('moab_ro', 'public.v_shared_current_facts', 'SELECT')",
                [],
                "GRANT SELECT ON TABLE public.v_shared_current_facts TO moab_ro",
                "REVOKE SELECT ON TABLE public.v_shared_current_facts FROM moab_ro",
            )
            cls._grant_if_missing(
                cursor,
                "SELECT has_function_privilege('moab_ro', 'public.fact_domain_key(text)', 'EXECUTE')",
                [],
                "GRANT EXECUTE ON FUNCTION public.fact_domain_key(text) TO moab_ro",
                "REVOKE EXECUTE ON FUNCTION public.fact_domain_key(text) FROM moab_ro",
            )

    @classmethod
    def _grant_if_missing(cls, cursor, check_sql, params, grant_sql, revoke_sql):
        cursor.execute(check_sql, params)
        if cursor.fetchone()[0]:
            return
        cursor.execute(grant_sql)
        cls._extra_revokes.append(revoke_sql)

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

    @classmethod
    def _cleanup_volume_database(cls):
        if cls._cleaned:
            return
        cls._cleaned = True
        errors = []
        for step in (cls._close_moab_ro, cls._flush_committed_fixture, cls._restore_moab_ro_role, cls._remove_moab_ro_alias):
            try:
                step()
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise errors[0]

    @classmethod
    def _close_moab_ro(cls):
        if "moab_ro" not in connections.settings:
            return
        if hasattr(connections._connections, "moab_ro"):
            connections["moab_ro"].close()
            delattr(connections._connections, "moab_ro")
        connection.close()

    @classmethod
    def _flush_committed_fixture(cls):
        case = cls("test_volume_seed_is_production_shaped")
        RealCommitTestCase._fixture_teardown(case)

    @classmethod
    def _restore_moab_ro_role(cls):
        if not cls._created_role and not cls._restore_password and not cls._extra_revokes:
            return
        connection.ensure_connection()
        if not connection.get_autocommit():
            connection.set_autocommit(True)
        with connection.cursor() as cursor:
            if cls._created_role:
                cursor.execute("DROP OWNED BY moab_ro")
                cursor.execute("DROP ROLE moab_ro")
                cls._created_role = False
                cls._extra_revokes = []
                return
            for revoke in cls._extra_revokes:
                cursor.execute(revoke)
            cls._extra_revokes = []
            if cls._restore_password:
                if cls._previous_password is None:
                    cursor.execute("ALTER ROLE moab_ro PASSWORD NULL")
                else:
                    cursor.execute(
                        "UPDATE pg_authid SET rolpassword = %s WHERE rolname = 'moab_ro'",
                        [cls._previous_password],
                    )
                cls._restore_password = False

    @classmethod
    def _remove_moab_ro_alias(cls):
        if not cls._alias_installed:
            return
        settings.DATABASES.pop("moab_ro", None)
        if connections.settings is not settings.DATABASES:
            connections.settings.pop("moab_ro", None)
        cls._alias_installed = False

    def test_volume_seed_is_production_shaped(self):
        total = HA_ENTITIES * HA_HISTORY + OTHER_ENTITIES * OTHER_HISTORY
        self.assertGreaterEqual(total, 300_000)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM facts_record_current")
            # One pointer per live source record, not per history row.
            self.assertEqual(cursor.fetchone()[0], HA_ENTITIES + OTHER_ENTITIES)

    def test_current_pointer_read_completes_on_production_volume(self):
        ro = connections["moab_ro"]
        self.assertIsNot(ro, connection)
        self.assertEqual(ro.alias, "moab_ro")
        self.assertEqual(ro.settings_dict["USER"], "moab_ro")
        with ro.cursor() as cursor:
            cursor.execute("""
                SELECT current_user,
                       current_setting('statement_timeout'),
                       current_setting('default_transaction_read_only')
            """)
            role_name, timeout, read_only = cursor.fetchone()
        self.assertEqual(role_name, "moab_ro")
        self.assertEqual(timeout, "15s")
        self.assertEqual(read_only, "on")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolconfig FROM pg_roles WHERE rolname = 'moab_ro'")
            configured = dict(item.split("=", 1) for item in (cursor.fetchone()[0] or []))
        self.assertEqual(configured.get("statement_timeout"), "15s")
        self.assertEqual(configured.get("default_transaction_read_only"), "on")

        scope = document_views.scope_for(self.world.olive)
        with CaptureQueriesContext(connection) as app_queries, CaptureQueriesContext(ro) as ro_queries:
            result = integrations.get("homeassistant").read("state", scope)
        ro_sql = " ".join(query["sql"] for query in ro_queries)
        app_sql = " ".join(query["sql"] for query in app_queries)
        self.assertIn("v_shared_current_facts", ro_sql)
        self.assertNotIn("statement_timeout", ro_sql.lower())
        self.assertNotIn("v_shared_current_facts", app_sql)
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
