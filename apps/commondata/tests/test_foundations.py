from importlib import import_module
from unittest.mock import MagicMock

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils.functional import SimpleLazyObject

from apps.commondata.services import configure_disabled_integration
from apps.moab.boards.models import PinnedViewShare
from config.db_router import ModuleRouter
from config.testkit import World, member


class StructureTests(TestCase):
    def test_hypertable_and_location_foreign_keys(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT time_interval FROM timescaledb_information.dimensions
                WHERE hypertable_schema = 'public' AND hypertable_name = 'telemetry_measurement'
            """)
            self.assertEqual(cursor.fetchone()[0].days, 7)
            cursor.execute("""
                SELECT conrelid::regclass::text FROM pg_constraint
                WHERE confrelid = 'public.locations_location'::regclass AND contype = 'f'
            """)
            self.assertTrue({"registry_gateway", "registry_twin"} <= {row[0] for row in cursor.fetchall()})

    def test_integration_configuration_is_inert_and_owner_scoped(self):
        world = World()
        viewer = member(world.olive, world.acme, "viewer@example.test")
        settings = dict(node=world.north, integration_key="sample", rbac_domain="operational",
                        target_scope={}, credential_env="SAMPLE_CREDENTIAL")
        with self.assertRaises(PermissionDenied):
            configure_disabled_integration(actor=viewer, **settings)
        configure_disabled_integration(actor=world.olive, **settings)
        with self.assertRaises(PermissionDenied):
            configure_disabled_integration(actor=world.olive, **{**settings, "node": world.south})
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled, cadence_seconds, credential_env FROM collector_integration")
            self.assertEqual(cursor.fetchall(), [(False, 300, ["SAMPLE_CREDENTIAL"])])


class RoutingTests(SimpleTestCase):
    @staticmethod
    def model(app_label):
        meta = type("Meta", (), {"app_label": app_label, "label": f"{app_label}.Example"})
        return type("Model", (), {"_meta": meta})

    def test_telemetry_migration_explains_missing_extension(self):
        guard = import_module("apps.commondata.migrations.0002_telemetry").require_timescaledb
        editor = MagicMock()
        editor.connection.cursor.return_value.__enter__.return_value.fetchone.return_value = None
        with self.assertRaisesMessage(RuntimeError, "Telemetry requires TimescaleDB in agora-db"):
            guard(None, editor)

    def test_lazy_authenticated_user_can_be_related_to_an_agora_model(self):
        user_model = get_user_model()
        self.assertTrue(ModuleRouter().allow_relation(SimpleLazyObject(user_model), user_model()))

    def test_module_aliases_and_unknown_model(self):
        router = ModuleRouter()
        for label, alias in (("accounts", "default"), ("moab_shared", "moab_ro"),
                             ("moab_local_documents", "default"), ("canopy_registry", "default")):
            self.assertEqual(router.db_for_read(self.model(label)), alias)
        for label in ("unrouted", "moab_shared"):
            with self.assertRaises(ImproperlyConfigured):
                router.db_for_write(self.model(label))
        with override_settings(AGORA_DB_ALIAS="agora_app"):
            self.assertEqual(router.db_for_read(self.model("moab")), "moab_app")
        self.assertTrue(router.allow_migrate("default", "accounts"))
        self.assertFalse(router.allow_migrate("canopy_app", "canopy_registry"))

    @override_settings(AGORA_DB_ALIAS="agora_app")
    def test_canopy_stays_on_its_role_when_the_web_connection_is_split(self):
        self.assertEqual(ModuleRouter().db_for_read(self.model("canopy_registry")), "canopy_app")

    def test_pinned_view_share_stays_on_the_audit_connection(self):
        router = ModuleRouter()
        self.assertEqual(router.db_for_read(PinnedViewShare), "default")
        self.assertEqual(router.db_for_write(PinnedViewShare), "default")
        with override_settings(AGORA_DB_ALIAS="agora_app"):
            self.assertEqual(router.db_for_read(PinnedViewShare), "agora_app")
