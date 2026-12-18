"""The code cutover leaves the objects the previous web build still reads.

Expand/contract (docs/deploy.md): migrate runs before the new web build, and a
failed pre-deploy keeps the previous build serving.
"""
import importlib

from django.db import connection, migrations
from django.test import TestCase

from apps.commondata.dbroles import relation_grants


class DemoCutoverTests(TestCase):
    def test_the_legacy_objects_and_the_kiosk_grant_stay_while_the_view_is_grant_only(self):
        kiosk = importlib.import_module("apps.moab.migrations.0006_delete_kiosksetting")
        operation = kiosk.Migration.operations[0]
        self.assertIsInstance(operation, migrations.SeparateDatabaseAndState)
        self.assertEqual(operation.database_operations, [])

        scope = importlib.import_module("apps.commondata.migrations.0006_drop_public_scope")
        self.assertNotIn("public_only", scope.SHARED_FACTS_VIEW)
        for step in scope.Migration.operations:
            sql = step.sql if isinstance(step.sql, str) else ""
            self.assertNotIn("DROP", sql.upper())
            self.assertNotIn("demo_owner_sub", sql)

        self.assertTrue(
            {"SELECT", "INSERT", "UPDATE", "DELETE"} <= relation_grants("moab_local.access_kiosksetting")["moab_app"]
        )
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT COUNT(*) FROM information_schema.tables
                   WHERE table_schema = 'moab_local' AND table_name = 'access_kiosksetting'"""
            )
            self.assertEqual(cursor.fetchone()[0], 1)
            cursor.execute(
                """SELECT data_type FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'collector_integration'
                     AND column_name = 'demo_owner_sub'"""
            )
            self.assertEqual(cursor.fetchone(), ("text",))
            cursor.execute("SELECT pg_get_viewdef('public.v_shared_facts'::regclass, true)")
            definition = cursor.fetchone()[0]
        self.assertNotIn("public_only", definition)
        self.assertIn("fact_grants", definition)
