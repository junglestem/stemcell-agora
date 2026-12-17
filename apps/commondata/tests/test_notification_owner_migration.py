"""The owner column has to land on a Phase A database that already has targets."""
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase

from apps.canopy import services
from apps.locations import services as locations
from config.testkit import ADDRESS, World


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    executor.loader.build_graph()


def _phase_a_threshold(cursor, location_id, identifier, label):
    cursor.execute(
        "INSERT INTO registry_device_type (key, label) VALUES (%s, %s) RETURNING id",
        [f"type-{identifier}", label],
    )
    device_type_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO registry_gateway (location_id, identifier) VALUES (%s, %s) RETURNING id",
        [location_id, f"gw-{identifier}"],
    )
    gateway_id = cursor.fetchone()[0]
    cursor.execute(
        """INSERT INTO registry_device (device_type_id, gateway_id, identifier, control_enabled)
           VALUES (%s, %s, %s, false)""",
        [device_type_id, gateway_id, f"dev-{identifier}"],
    )
    cursor.execute(
        "INSERT INTO registry_twin (location_id, label) VALUES (%s, %s) RETURNING id",
        [location_id, label],
    )
    twin_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO registry_metric (device_type_id, key, unit) VALUES (%s, 'temp', 'C') RETURNING id",
        [device_type_id],
    )
    metric_id = cursor.fetchone()[0]
    cursor.execute(
        """INSERT INTO registry_twin_threshold (twin_id, metric_id, lower_bound, upper_bound)
           VALUES (%s, %s, 0, 10) RETURNING id""",
        [twin_id, metric_id],
    )
    return cursor.fetchone()[0]


def _target(cursor, address):
    cursor.execute(
        "INSERT INTO registry_notification_target (address) VALUES (%s) RETURNING id",
        [address],
    )
    return cursor.fetchone()[0]


def _route(cursor, threshold_id, target_id):
    cursor.execute(
        "INSERT INTO registry_notification_route (threshold_id, target_id) VALUES (%s, %s)",
        [threshold_id, target_id],
    )


class NotificationOwnerMigrationTests(TestCase):
    def test_a_populated_phase_a_schema_keeps_only_unambiguous_routes(self):
        world = World()
        globex, gina, _root = world.second_tenant()
        site = locations.create_site(gina, globex, "production_site", name="Globex North", **ADDRESS)
        leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
        try:
            _migrate([("commondata", "0004_fact_grants")])
            with connection.cursor() as cursor:
                north = _phase_a_threshold(cursor, world.loc_north.pk, "north", "North")
                south = _phase_a_threshold(cursor, world.loc_south.pk, "south", "South")
                other = _phase_a_threshold(cursor, site.pk, "globex", "Globex")
                owned = _target(cursor, "ops@acme.example")
                foreign = _target(cursor, "pager@globex.example")
                shared = _target(cursor, "shared@both.example")
                _target(cursor, "orphan@example")
                _route(cursor, north, owned)
                _route(cursor, south, owned)
                _route(cursor, other, foreign)
                _route(cursor, north, shared)
                _route(cursor, other, shared)
            _migrate([("commondata", "0004_notification_target_tenant")])
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT is_nullable FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'registry_notification_target'
                      AND column_name = 'tenant_id'
                    """
                )
                self.assertEqual(cursor.fetchone()[0], "NO")
                cursor.execute(
                    "SELECT address, tenant_id FROM registry_notification_target ORDER BY address"
                )
                self.assertEqual(
                    cursor.fetchall(),
                    [("ops@acme.example", world.acme.pk), ("pager@globex.example", globex.pk)],
                )
                cursor.execute(
                    """
                    SELECT target.address
                    FROM registry_notification_route AS route
                    JOIN registry_notification_target AS target ON target.id = route.target_id
                    ORDER BY target.address, route.threshold_id
                    """
                )
                self.assertEqual(
                    [row[0] for row in cursor.fetchall()],
                    ["ops@acme.example", "ops@acme.example", "pager@globex.example"],
                )
            # The SQL above stops at the owner-column migration. Current Canopy
            # services also read the parity columns added after that point.
            _migrate(leaves)
            addresses = [row.address for row in services.list_notification_targets(world.olive)]
            self.assertEqual(addresses, ["ops@acme.example"])
            rendered = "\n".join(services.generate_grafana(world.olive).values())
            self.assertIn("ops@acme.example", rendered)
            self.assertNotIn("shared@both.example", rendered)
            self.assertNotIn("orphan@example", rendered)
            self.assertNotIn("pager@globex.example", rendered)
        finally:
            _migrate(leaves)
