"""Canopy door, registry, and control. The collector is not asked to publish."""
import json
import sys
import uuid

from django.db import connection
from django.test import TestCase, SimpleTestCase, override_settings

from apps.canopy import credentials, services
from config.doors import shared_cookie_domain
from apps.canopy.models import ControlCommand, GeneratedDashboard, Twin
from config.testkit import PASSWORD, World, member

HOST = "canopy.test"


def setUpModule():
    """The publish trigger accepts canopy_app only. Create that role outside the test transaction."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        row = cursor.fetchone()
        if row is None or not row[0]:
            return
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'canopy_app'")
        if cursor.fetchone() is None:
            cursor.execute("CREATE ROLE canopy_app NOLOGIN")
        cursor.execute("GRANT canopy_app TO CURRENT_USER")
        cursor.execute("GRANT SELECT, INSERT ON public.control_command TO canopy_app")
        cursor.execute(
            "GRANT UPDATE (status, published_at, cancelled_at) ON public.control_command TO canopy_app"
        )
        cursor.execute("GRANT SELECT ON public.control_endpoint, public.registry_device TO canopy_app")
        cursor.execute("GRANT INSERT ON public.control_command_audit TO canopy_app")


def _count(sql):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()[0]


def _audits(command_id=None):
    with connection.cursor() as cursor:
        if command_id is None:
            cursor.execute(
                "SELECT event, error_class, command_snapshot::text FROM control_command_audit ORDER BY id"
            )
        else:
            cursor.execute(
                """SELECT event, error_class, command_snapshot::text FROM control_command_audit
                   WHERE command_id = %s ORDER BY id""",
                [command_id],
            )
        return cursor.fetchall()


def _plant(owner, location):
    services.create_device_type(owner, key="meter", label="Meter")
    gateway = services.create_gateway(owner, location_id=location.pk, identifier="gw-1")
    device = services.create_device(
        owner, device_type_key="meter", gateway_id=gateway.pk, identifier="dev-1", control_enabled=True,
    )
    twin = services.create_twin(owner, location_id=location.pk, label="North twin")
    return gateway, device, twin


class CookieDomainTests(SimpleTestCase):
    def test_stack_parent_is_shared_and_the_bare_zone_is_not(self):
        self.assertEqual(
            shared_cookie_domain("canopy.client.jstem.io", "agora.client.jstem.io"),
            ".client.jstem.io",
        )
        self.assertEqual(shared_cookie_domain("canopy.jstem.io", "agora.jstem.io"), "")
        self.assertEqual(shared_cookie_domain("localhost", "localhost"), "")
        self.assertEqual(shared_cookie_domain("", "agora.client.jstem.io"), "")


class CredentialTests(SimpleTestCase):
    def test_mqtt_hash_verifies_and_does_not_keep_the_password(self):
        password = credentials.new_mqtt_password()
        digest = credentials.hash_mqtt_password(password)
        self.assertTrue(digest.startswith("$7$"))
        self.assertNotIn(password, digest)
        self.assertTrue(credentials.verify_mqtt_password(password, digest))
        self.assertFalse(credentials.verify_mqtt_password("nope", digest))


@override_settings(CANOPY_HOST=HOST, ALLOWED_HOSTS=[HOST, "localhost", "127.0.0.1"])
class DoorTests(TestCase):
    def test_each_host_serves_only_its_own_door(self):
        self.assertEqual(self.client.get("/healthz", HTTP_HOST=HOST).status_code, 200)
        self.assertEqual(self.client.get("/sites/", HTTP_HOST=HOST).status_code, 404)
        self.assertEqual(self.client.get("/people/", HTTP_HOST=HOST).status_code, 404)
        self.assertEqual(self.client.get("/.well-known/openid-configuration", HTTP_HOST=HOST).status_code, 404)
        self.assertEqual(self.client.get("/local-access/", HTTP_HOST=HOST).status_code, 404)
        self.assertEqual(self.client.get("/registry/gateways/", HTTP_HOST="localhost").status_code, 404)
        self.assertEqual(self.client.get("/", HTTP_HOST="localhost").status_code, 302)

    def test_sign_on_at_the_canopy_door_is_the_accounts_login(self):
        world = World()
        anonymous = self.client.get("/", HTTP_HOST=HOST)
        self.assertEqual(anonymous.status_code, 302)
        self.assertIn("/login/", anonymous["Location"])
        signed = self.client.post(
            "/login/", {"email": world.olive.email, "password": PASSWORD}, HTTP_HOST=HOST,
        )
        self.assertEqual(signed.status_code, 302)
        home = self.client.get("/", HTTP_HOST=HOST)
        self.assertContains(home, "Canopy")
        agora = self.client.get("/", HTTP_HOST="localhost")
        self.assertContains(agora, "People")
        self.assertNotContains(agora, "Add gateway")

    def test_a_site_manager_is_turned_away(self):
        world = World()
        manager = member(world.olive, world.acme, "sam@acme.example", (world.north, "agora.site_manager"))
        self.client.force_login(manager)
        self.assertEqual(self.client.get("/", HTTP_HOST=HOST).status_code, 403)
        self.assertEqual(services.list_gateways(manager), [])

    def test_the_owner_can_add_a_gateway_from_the_door(self):
        world = World()
        self.client.force_login(world.olive)
        response = self.client.post(
            "/registry/gateways/",
            {"location_id": str(world.loc_north.pk), "identifier": "door-gw"},
            HTTP_HOST=HOST,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual([row.identifier for row in services.list_gateways(world.olive)], ["door-gw"])


class RegistryTests(TestCase):
    def test_a_registry_write_does_not_insert_telemetry(self):
        world = World()
        before = _count("SELECT count(*) FROM telemetry_measurement")
        _gateway, device, twin = _plant(world.olive, world.loc_north)
        services.create_sensor(world.olive, device_id=device.pk, key="temp", twin_id=twin.pk)
        self.assertEqual(_count("SELECT count(*) FROM telemetry_measurement"), before)
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO telemetry_measurement (sensor_id, metric, ts, twin_id, value)
                   VALUES (%s, 'temp', now(), %s, 21.5)""",
                [device.pk, twin.pk],
            )
        self.assertEqual(services.measurements(world.olive, twin.pk)[0]["value"], 21.5)

    def test_another_tenant_and_an_anonymous_caller_see_nothing(self):
        world = World()
        _plant(world.olive, world.loc_north)
        _tenant, gina, _root = world.second_tenant()
        self.assertEqual(services.list_gateways(gina), [])
        self.assertEqual(services.list_devices(None), [])
        with self.assertRaises(services.Missing):
            services.create_gateway(gina, location_id=world.loc_north.pk, identifier="other")

    def test_a_new_bind_on_an_archived_site_is_refused_and_the_old_one_still_lists(self):
        world = World()
        gateway, _device, _twin = _plant(world.olive, world.loc_north)
        from apps.locations import services as locations
        locations.archive_location(world.olive, world.loc_north)
        self.assertEqual(services.list_gateways(world.olive), [gateway])
        with self.assertRaises(services.Missing):
            services.create_gateway(world.olive, location_id=world.loc_north.pk, identifier="gw-2")

    def test_a_credential_is_stored_as_a_digest(self):
        world = World()
        _gateway, device, _twin = _plant(world.olive, world.loc_north)
        password = services.issue_device_credential(world.olive, device.pk)
        with connection.cursor() as cursor:
            cursor.execute("SELECT credential_digest FROM registry_device_credential WHERE device_id = %s", [device.pk])
            digest = cursor.fetchone()[0]
        self.assertTrue(digest.startswith("$7$"))
        self.assertNotIn(password, digest)
        files = services.broker_files(world.olive)
        self.assertIn("user agora-collector", files["acl"])
        self.assertIn("topic write canopy/cmd/#", files["acl"])
        self.assertIn("topic read canopy/cmd/dev-1/#", files["acl"])
        self.assertNotIn(password, files["passwd"])


class ControlTests(TestCase):
    def _endpoint(self, owner, device, **extra):
        return services.declare_endpoint(
            owner, device_id=device.pk, endpoint_key="set-point", parameter_schema={"fields": {}},
            min_tier="tenant_admin", ack_timeout_seconds=30, active=True, **extra,
        )

    def test_publish_marks_one_row_and_does_not_dial_mqtt(self):
        world = World()
        _gateway, device, _twin = _plant(world.olive, world.loc_north)
        self._endpoint(world.olive, device)
        command = services.draft_command(
            world.olive, device_id=device.pk, endpoint_key="set-point", parameters={}, reason="evening setback",
        )
        published = services.publish_command(world.olive, command.pk)
        self.assertEqual(published.status, "published")
        self.assertIsNotNone(published.published_at)
        self.assertEqual(_count("SELECT count(*) FROM control_command WHERE status = 'published'"), 1)
        rows = _audits(command.pk)
        self.assertEqual([(event, error) for event, error, _snapshot in rows], [("drafted", None), ("published", None)])
        self.assertEqual(json.loads(rows[0][2]), {"endpoint_key": "set-point", "parameters": {}})
        self.assertEqual(json.loads(rows[1][2]), {"endpoint_key": "set-point", "topic": "canopy/cmd/dev-1/set-point"})
        self.assertFalse(any(name.startswith("paho") for name in sys.modules))

    def test_disabled_control_expired_draft_and_a_low_tier_are_denied(self):
        world = World()
        _gateway, device, _twin = _plant(world.olive, world.loc_north)
        device.control_enabled = False
        device.save(update_fields=["control_enabled"])
        self._endpoint(world.olive, device)
        with self.assertRaises(services.Refused) as caught:
            services.draft_command(
                world.olive, device_id=device.pk, endpoint_key="set-point", parameters={}, reason="no",
            )
        self.assertEqual(caught.exception.error_class, "control_disabled")
        self.assertEqual(_count("SELECT count(*) FROM control_command"), 0)
        self.assertEqual(_audits()[0][0], "denied")

        device.control_enabled = True
        device.save(update_fields=["control_enabled"])
        expired_id = uuid.uuid4()
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO control_command (
                       id, device_id, endpoint_key, actor_sub, topic, parameters, pre_state_snapshot,
                       reason, status, created_at, expires_at
                   ) VALUES (
                       %s, %s, 'set-point', %s, 'canopy/cmd/dev-1/set-point', '{}'::jsonb, '{}'::jsonb,
                       'stale', 'draft', now() - interval '10 minutes', now() - interval '1 minute'
                   )""",
                [expired_id, device.pk, str(world.olive.pk)],
            )
        with self.assertRaises(services.Refused) as expired:
            services.publish_command(world.olive, expired_id)
        self.assertEqual(expired.exception.error_class, "draft_expired")
        self.assertEqual(ControlCommand.objects.get(pk=expired_id).status, "draft")

        admin = member(world.olive, world.acme, "ada@acme.example", (world.acme_root, "agora.tenant_admin"))
        services.declare_endpoint(
            world.olive, device_id=device.pk, endpoint_key="owner-only", parameter_schema={"fields": {}},
            min_tier="tenant_owner", ack_timeout_seconds=30, active=True,
        )
        with self.assertRaises(services.Refused) as low:
            services.draft_command(
                admin, device_id=device.pk, endpoint_key="owner-only", parameters={}, reason="admin try",
            )
        self.assertEqual(low.exception.error_class, "tier_insufficient")

    def test_a_secret_parameter_and_a_step_up_endpoint_are_refused(self):
        world = World()
        _gateway, device, _twin = _plant(world.olive, world.loc_north)
        self._endpoint(world.olive, device)
        with self.assertRaises(services.Refused) as secret:
            services.draft_command(
                world.olive, device_id=device.pk, endpoint_key="set-point",
                parameters={"password": "hunter2"}, reason="leak",
            )
        self.assertEqual(secret.exception.error_class, "credential_in_body")
        snapshots = " ".join(row[2] or "" for row in _audits())
        self.assertNotIn("hunter2", snapshots)

        services.declare_endpoint(
            world.olive, device_id=device.pk, endpoint_key="step", parameter_schema={"fields": {}},
            min_tier="tenant_admin", ack_timeout_seconds=30, active=True, step_up_required=True,
        )
        with self.assertRaises(services.Refused) as stepped:
            services.draft_command(
                world.olive, device_id=device.pk, endpoint_key="step", parameters={}, reason="now",
            )
        self.assertEqual(stepped.exception.error_class, "step_up_required")


class GrafanaTests(TestCase):
    def test_the_bundle_uses_grafana_ro_and_tombstones_a_removed_twin(self):
        world = World()
        _gateway, _device, twin = _plant(world.olive, world.loc_north)
        files = services.generate_grafana(world.olive)
        rendered = "\n".join(files.values())
        self.assertIn("grafana_ro", rendered)
        self.assertNotIn("financial", rendered)
        self.assertNotIn("people", rendered)
        self.assertEqual(GeneratedDashboard.objects.count(), 1)
        Twin.objects.filter(pk=twin.pk).delete()
        again = services.generate_grafana(world.olive)
        self.assertIn('"delete": true', again["dashboards/tombstones.json"])
        self.assertEqual(GeneratedDashboard.objects.count(), 0)
