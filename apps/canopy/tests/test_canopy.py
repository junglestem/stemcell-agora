"""Canopy door, registry, and control. The collector is not asked to publish."""
import json
import os
import re
import sys
import time
import uuid
from importlib.util import find_spec
from io import StringIO
from shutil import which
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import Client, TestCase, SimpleTestCase, override_settings
from django.urls import NoReverseMatch, reverse

from apps.canopy import credentials, services
from apps.canopy.management.commands.reconcile_junglestem_canopy import reconcile
from config.doors import shared_cookie_domain
from apps.canopy.models import (
    ControlCommand,
    ControlCommandAudit,
    Device,
    DeviceCredential,
    DeviceType,
    Gateway,
    NotificationRoute,
    NotificationTarget,
    Sensor,
    Twin,
    WebhookSource,
)
from config.testkit import ADDRESS, PASSWORD, RealCommitTestCase, World, member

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


def _query_has(url, key, value):
    return re.search(rf"(?:^|[?&]){re.escape(key)}={re.escape(value)}(?:&|$)", url) is not None


def _registry_state(html):
    fields = {}
    for element_id in ("registry-table-state", "registry-table-sort"):
        block = re.search(rf'id="{element_id}".*?</div>', html, re.S)
        if block is None:
            continue
        fields.update(re.findall(r'name="([^"]+)" value="([^"]*)"', block.group(0)))
    return fields


def _fragment_form_action(html):
    """The action the slide-over keeps after #registry-detail moves into the list document."""
    section = re.search(r'<section id="registry-detail".*?</section>', html, re.S)
    if section is None:
        return ""
    form = re.search(r"<form\b([^>]*)>", section.group(0))
    if form is None:
        return ""
    action = re.search(r'\baction="([^"]*)"', form.group(1))
    return action.group(1) if action else ""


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

    def test_the_username_carries_the_generation(self):
        self.assertEqual(credentials.mqtt_username("gw-01", 3), "gw-01~3")


@override_settings(CANOPY_HOST="canopy.junglestem.jstem.io", ALLOWED_HOSTS=["canopy.junglestem.jstem.io"])
class SplitConnectionHomeTests(RealCommitTestCase):
    def test_authenticated_canopy_home_uses_canopy_connection(self):
        world = World()
        self.client.force_login(world.olive)
        # Exercise the deployed router against the same test database on a separate connection.
        with (
            patch.dict(connections.databases, canopy_app=connection.settings_dict.copy()),
            patch.object(type(self), "databases", {"default", "canopy_app"}),
        ):
            try:
                response = self.client.get("/", HTTP_HOST="canopy.junglestem.jstem.io", secure=True)
                self.assertContains(response, "Canopy")
            finally:
                connections["canopy_app"].close()
                del connections["canopy_app"]


@override_settings(CANOPY_HOST=HOST, ALLOWED_HOSTS=[HOST, "localhost", "127.0.0.1"])
class DoorTests(TestCase):
    def test_each_host_serves_only_its_own_door(self):
        self.assertEqual(self.client.get("/healthz", HTTP_HOST=HOST).status_code, 200)
        self.assertEqual(self.client.get("/sites/", HTTP_HOST=HOST).status_code, 301)
        self.assertEqual(self.client.get("/organizations/users/", HTTP_HOST=HOST).status_code, 302)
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
        self.assertContains(agora, 'title="Users"')
        self.assertNotContains(agora, "Add gateway")

    def test_reconciled_registry_renders_in_canopy(self):
        world = World()
        inventory = (
            {10: str(world.north.pk)},
            [(20, 10, "old-gateway")],
            [(30, 10, "cold-room", "Cold room")],
            [(40, 20, 30)],
            {"gateway": "Gateway", "sensor": "Sensor"},
            [(20, "old-gateway", "gateway"), (40, "old-sensor", "sensor")],
        )
        self.assertEqual(reconcile("default", world.acme, inventory, False), (2, 1, 2, 1, 1))
        self.assertEqual(reconcile("default", world.acme, inventory, False), (2, 1, 2, 1, 1))
        self.client.force_login(world.olive)
        home = self.client.get("/", HTTP_HOST=HOST)
        self.assertContains(home, "shell-profile")
        for section, label in (("devices", "old-sensor"), ("twins", "cold-room"), ("sensors", "old-sensor")):
            self.assertContains(self.client.get(f"/registry/{section}/view", HTTP_HOST=HOST), label)
        self.assertNotContains(home, 'data-app-id="canopy"')
        self.assertContains(home, 'href="/help/user-guide/"')
        help_page = self.client.get("/application/help/view", HTTP_HOST=HOST)
        self.assertContains(help_page, "Help · Canopy")
        self.assertEqual(self.client.get("/.well-known/stemcell-suite.json", HTTP_HOST=HOST).status_code, 404)
        gateways = self.client.get("/administration/gateways/view", HTTP_HOST=HOST)
        self.assertContains(gateways, world.loc_north.name)
        self.assertContains(gateways, "old-gateway")
        result = self.client.get("/administration/gateways/view", {"q": "missing"}, HTTP_HOST=HOST,
                                 HTTP_HX_REQUEST="true")
        self.assertNotContains(result, "old-gateway")
        self.assertContains(result, "No gateways found.")

    def test_shared_names_reverse_to_observe_and_legacy_paths_still_open(self):
        self.assertEqual(reverse("admin_gateways_view", urlconf="apps.canopy.host_urls"), "/monitor/telemetry/gateways/")
        self.assertEqual(reverse("legacy_admin_gateways_view", urlconf="apps.canopy.host_urls"), "/administration/gateways/view")
        self.assertEqual(reverse("create_metric", urlconf="apps.canopy.host_urls"), "/configure/telemetry/metrics/add/")
        self.assertEqual(reverse("legacy_create_metric", urlconf="apps.canopy.host_urls"), "/registry/metrics/")
        self.assertEqual(reverse("broker", urlconf="apps.canopy.host_urls"), "/observe/connections/broker/")
        self.assertEqual(reverse("legacy_broker", urlconf="apps.canopy.host_urls"), "/broker/")
        self.assertEqual(reverse("grafana", urlconf="apps.canopy.host_urls"), "/observe/telemetry/grafana/download/")
        self.assertEqual(reverse("legacy_grafana", urlconf="apps.canopy.host_urls"), "/grafana/")
        self.assertEqual(reverse("canopy_registry", args=["devices"], urlconf="apps.canopy.host_urls"), "/monitor/telemetry/devices/")
        self.assertEqual(reverse("legacy_canopy_registry", args=["devices"], urlconf="apps.canopy.host_urls"), "/registry/devices/view")
        self.assertEqual(reverse("declare_endpoint", urlconf="apps.canopy.host_urls"), "/control/endpoints/")
        self.assertEqual(reverse("admin_gateways_view", urlconf="config.urls"), "/monitor/telemetry/gateways/")
        with self.assertRaises(NoReverseMatch):
            reverse("legacy_admin_gateways_view", urlconf="config.urls")

        world = World()
        self.client.force_login(world.olive)
        for path in (
            "/",
            "/administration/gateways/view",
            "/registry/devices/view",
            "/broker/",
            "/observe/",
            "/monitor/telemetry/gateways/",
            "/monitor/telemetry/devices/",
            "/observe/connections/broker/",
            "/configure/telemetry/metrics/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, HTTP_HOST=HOST).status_code, 200)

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

    def test_a_stored_canopy_role_does_not_admit_anyone(self):
        world = World()
        legacy = member(world.olive, world.acme, "legacy@acme.example", (world.acme_root, "canopy.admin"))
        self.client.force_login(legacy)
        self.assertEqual(self.client.get("/", HTTP_HOST=HOST).status_code, 403)
        self.assertFalse(services.reachable(legacy))

    def test_the_door_registers_the_in_scope_records_and_delivers_the_bundle(self):
        world = World()
        self.client.force_login(world.olive)
        self.assertEqual(self.client.post(
            "/registry/device-types/", {"key": "meter", "label": "Meter"}, HTTP_HOST=HOST,
        ).status_code, 302)
        self.assertEqual(self.client.post(
            "/registry/gateways/",
            {"location_id": str(world.loc_north.pk), "identifier": "door-gw"},
            HTTP_HOST=HOST,
        ).status_code, 302)
        gateway = services.list_gateways(world.olive)[0]
        self.assertEqual(self.client.post(
            "/registry/devices/",
            {"device_type": "meter", "gateway_id": gateway.pk, "identifier": "door-dev", "control_enabled": "on"},
            HTTP_HOST=HOST,
        ).status_code, 302)
        device = services.list_devices(world.olive)[0]
        self.assertEqual(self.client.post(
            "/registry/twins/",
            {"location_id": str(world.loc_north.pk), "label": "Door twin"},
            HTTP_HOST=HOST,
        ).status_code, 302)
        twin = services.list_twins(world.olive)[0]
        self.assertEqual(self.client.post(
            "/registry/sensors/",
            {"device_id": device.pk, "twin_id": twin.pk, "key": "temp"},
            HTTP_HOST=HOST,
        ).status_code, 302)
        self.assertEqual(self.client.post(
            "/registry/metrics/",
            {"device_type": "meter", "key": "temp", "unit": "C"},
            HTTP_HOST=HOST,
        ).status_code, 302)
        self.assertEqual(self.client.post(
            "/registry/thresholds/",
            {"twin_id": twin.pk, "metric_key": "temp", "lower": "1", "upper": "9"},
            HTTP_HOST=HOST,
        ).status_code, 302)
        self.assertEqual(self.client.post(
            "/registry/targets/",
            {"tenant_id": str(world.acme.pk), "address": "ops@acme.example"},
            HTTP_HOST=HOST,
        ).status_code, 302)
        threshold = services.list_thresholds(world.olive)[0]
        target = services.list_notification_targets(world.olive)[0]
        self.assertEqual(self.client.post(
            "/registry/routes/",
            {"threshold_id": threshold.pk, "target_id": target.pk},
            HTTP_HOST=HOST,
        ).status_code, 302)
        home = self.client.get("/", HTTP_HOST=HOST)
        detail = self.client.get(f"/registry/twins/{twin.pk}/", HTTP_HOST=HOST)
        self.assertContains(detail, "door-dev · temp")
        self.assertContains(home, "ops@acme.example")
        bundle = self.client.post("/grafana/", HTTP_HOST=HOST)
        self.assertRedirects(bundle, "/configure/telemetry/metrics/", fetch_redirect_response=False)
        self.assertNotIn("grafana", bundle.get("Content-Type", ""))
        issued = self.client.post("/registry/credentials/", {"device_id": device.pk}, HTTP_HOST=HOST)
        self.assertIn("no-store", issued["Cache-Control"])
        secret = re.search(r'id="issued-secret">([^<]+)', issued.content.decode()).group(1)
        self.assertNotContains(self.client.get("/", HTTP_HOST=HOST), secret)
        hooked = self.client.post(
            "/registry/webhooks/", {"device_id": device.pk, "source_key": "plant"}, HTTP_HOST=HOST,
        )
        token = re.search(r'id="issued-secret">([^<]+)', hooked.content.decode()).group(1)
        self.assertNotContains(self.client.get("/", HTTP_HOST=HOST), token)

    def test_the_door_submits_the_control_schema_and_parameters(self):
        world = World()
        self.client.force_login(world.olive)
        _gateway, device, _twin = _plant(world.olive, world.loc_north)
        blank = self.client.post(
            "/control/endpoints/",
            {
                "device_id": device.pk, "endpoint_key": "set-point", "parameter_schema": "",
                "min_tier": "tenant_admin", "ack_timeout_seconds": "30", "active": "on",
            },
            HTTP_HOST=HOST,
        )
        self.assertContains(blank, "parameter_schema")
        schema = {"fields": {"setpoint": {"type": "integer", "min": 0, "max": 10}}}
        declared = self.client.post(
            "/control/endpoints/",
            {
                "device_id": device.pk, "endpoint_key": "set-point",
                "parameter_schema": json.dumps(schema), "min_tier": "tenant_admin",
                "ack_timeout_seconds": "30", "active": "on",
            },
            HTTP_HOST=HOST,
        )
        self.assertEqual(declared.status_code, 302)
        drafted = self.client.post(
            "/control/drafts/",
            {
                "device_id": device.pk, "endpoint_key": "set-point",
                "parameters": json.dumps({"setpoint": 4}), "reason": "evening",
            },
            HTTP_HOST=HOST,
        )
        self.assertEqual(drafted.status_code, 302)
        self.assertEqual(ControlCommand.objects.get().parameters, {"setpoint": 4})


class _RollbackSource:
    """The statements source_registry sends, answered without a second database."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        compact = " ".join(sql.split())
        self.calls.append(compact)
        self._rows = []
        for needle, rows in self.answers:
            if needle in compact:
                self._rows = rows
                break
        return self

    def fetchall(self):
        return self._rows


class RollbackRegistryCommandTests(TestCase):
    def setUp(self):
        self.world = World()
        self.world.acme.slug = "junglestem"
        self.world.acme.save(update_fields=["slug"])

    def _registry_counts(self):
        return (
            DeviceType.objects.count(),
            Gateway.objects.count(),
            Device.objects.count(),
            Twin.objects.count(),
            Sensor.objects.count(),
        )

    def _call(self, source):
        output = StringIO()
        with (
            patch.dict(os.environ, {"LEGACY_CANOPY_DATABASE_URL": "postgresql://rollback/readonly"}),
            patch(
                "apps.canopy.management.commands.reconcile_junglestem_canopy.psycopg.connect",
                return_value=source,
            ) as connect,
        ):
            call_command("reconcile_junglestem_canopy", stdout=output)
        connect.assert_called_once_with("postgresql://rollback/readonly")
        return output.getvalue()

    def test_an_empty_legacy_registry_exits_clean_without_writes(self):
        source = _RollbackSource([("FROM clients", [])])
        before = self._registry_counts()
        message = self._call(source)
        self.assertEqual(message, "The legacy Canopy registry is empty; there is nothing to reconcile.\n")
        self.assertEqual(self._registry_counts(), before)
        self.assertEqual(source.calls, [
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",
            "SELECT id FROM clients WHERE is_operator <> 0",
        ])

    def test_one_operator_company_still_reconciles(self):
        node_id = str(self.world.north.pk)
        source = _RollbackSource([
            ("FROM clients", [(7,)]),
            ("FROM locations", [(10, node_id)]),
            ("FROM registry_gateway", [(20, 10, "old-gateway")]),
            ("FROM registry_twin", [(30, 10, "cold-room", "Cold room")]),
            ("FROM registry_sensor", [(40, 20, 30)]),
            ("FROM registry_device_type", [("gateway", "Gateway"), ("sensor", "Sensor")]),
            ("FROM registry_device d", [(20, "old-gateway", "gateway"), (40, "old-sensor", "sensor")]),
        ])
        message = self._call(source)
        self.assertIn("Rollback operator company 7 ->", message)
        self.assertIn("Verified jungleSTEM registry: device types=2, gateways=1, devices=2, twins=1, sensors=1", message)
        self.assertNotIn("nothing to reconcile", message)
        self.assertEqual(self._registry_counts(), (2, 1, 2, 1, 1))
        self.assertTrue(any("FROM registry_device d" in sql for sql in source.calls))

    def test_several_operator_companies_stay_an_error(self):
        source = _RollbackSource([("FROM clients", [(7,), (8,)])])
        before = self._registry_counts()
        with (
            patch.dict(os.environ, {"LEGACY_CANOPY_DATABASE_URL": "postgresql://rollback/readonly"}),
            patch(
                "apps.canopy.management.commands.reconcile_junglestem_canopy.psycopg.connect",
                return_value=source,
            ),
            self.assertRaisesMessage(CommandError, "Expected exactly one operator company in the rollback database."),
        ):
            call_command("reconcile_junglestem_canopy", stdout=StringIO())
        self.assertEqual(self._registry_counts(), before)
        self.assertFalse(any("registry_" in sql for sql in source.calls))


class RegistryTests(TestCase):
    def test_a_registry_write_does_not_insert_telemetry(self):
        world = World()
        before = _count("SELECT count(*) FROM telemetry_measurement")
        _gateway, device, twin = _plant(world.olive, world.loc_north)
        sensor = services.create_sensor(world.olive, device_id=device.pk, key="temp", twin_id=twin.pk)
        self.assertEqual(_count("SELECT count(*) FROM telemetry_measurement"), before)
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO telemetry_measurement (sensor_id, metric, ts, twin_id, value)
                   VALUES (%s, 'temp', now(), %s, 21.5)""",
                [sensor.pk, twin.pk],
            )
            cursor.execute("SELECT sensor_id FROM telemetry_measurement")
            self.assertEqual(cursor.fetchone()[0], sensor.pk)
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

    def test_broker_files_use_an_existing_username(self):
        world = World()
        _gateway, device, _twin = _plant(world.olive, world.loc_north)
        digest = credentials.hash_mqtt_password("device-secret")
        DeviceCredential.objects.create(device=device, credential_digest=digest)
        files = services.broker_files(world.olive)
        username = "dev-1~1"
        self.assertIn(f"{username}:{digest}", files["passwd"].splitlines())
        self.assertNotIn(f"{device.identifier}:{digest}", files["passwd"].splitlines())
        self.assertIn(f"user {username}", files["acl"].splitlines())
        self.assertNotIn(f"user {device.identifier}", files["acl"].splitlines())
        self.assertIn("topic read canopy/cmd/dev-1/#", files["acl"].splitlines())


class ControlTests(TestCase):
    def _endpoint(self, owner, device, **extra):
        return services.declare_endpoint(
            owner, device_id=device.pk, endpoint_key="set-point", parameter_schema={"fields": {}},
            min_tier="tenant_admin", ack_timeout_seconds=30, active=True, **extra,
        )

    def test_publish_marks_one_row_and_does_not_dial_mqtt(self):
        world = World()
        _gateway, device, twin = _plant(world.olive, world.loc_north)
        sensor = services.create_sensor(world.olive, device_id=device.pk, key="temp", twin_id=twin.pk)
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO telemetry_measurement (sensor_id, metric, ts, twin_id, value)
                   VALUES (%s, 'temp', now(), %s, 21.5)""",
                [sensor.pk, twin.pk],
            )
        self._endpoint(world.olive, device)
        command = services.draft_command(
            world.olive, device_id=device.pk, endpoint_key="set-point", parameters={}, reason="evening setback",
        )
        self.assertEqual(float(command.pre_state_snapshot["temp"]["value"]), 21.5)
        published = services.publish_command(world.olive, command.pk)
        self.assertEqual(published.status, "published")
        self.assertEqual(float(published.pre_state_snapshot["temp"]["value"]), 21.5)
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

    def test_an_owner_elsewhere_cannot_clear_an_owner_only_endpoint_here(self):
        world = World()
        _gateway, home, _twin = _plant(world.olive, world.loc_north)
        globex, gina, groot = world.second_tenant()
        from apps.access import services as access
        from apps.access.resolver import AccessResolver
        from apps.locations import services as locations
        access.invite_member(gina, globex, world.olive.email, world.olive.name)
        access.grant_role(gina, world.olive, groot, "agora.tenant_admin")
        self.assertEqual(AccessResolver().access_for(world.olive.pk)[0], "tenant_owner")
        site = locations.create_site(gina, globex, "production_site", name="Globex North", **ADDRESS)
        gateway = services.create_gateway(gina, location_id=site.pk, identifier="gw-g")
        device = services.create_device(
            gina, device_type_key="meter", gateway_id=gateway.pk, identifier="dev-g", control_enabled=True,
        )
        services.declare_endpoint(
            gina, device_id=device.pk, endpoint_key="owner-only", parameter_schema={"fields": {}},
            min_tier="tenant_owner", ack_timeout_seconds=30, active=True,
        )
        services.declare_endpoint(
            gina, device_id=device.pk, endpoint_key="admin-ok", parameter_schema={"fields": {}},
            min_tier="tenant_admin", ack_timeout_seconds=30, active=True,
        )
        with self.assertRaises(services.Refused) as drafted:
            services.draft_command(
                world.olive, device_id=device.pk, endpoint_key="owner-only", parameters={}, reason="from home",
            )
        self.assertEqual(drafted.exception.error_class, "tier_insufficient")
        command = services.draft_command(
            gina, device_id=device.pk, endpoint_key="owner-only", parameters={}, reason="local owner",
        )
        with self.assertRaises(services.Refused) as published:
            services.publish_command(world.olive, command.pk)
        self.assertEqual(published.exception.error_class, "tier_insufficient")
        self.assertEqual(ControlCommand.objects.get(pk=command.pk).status, "draft")
        admin_command = services.draft_command(
            world.olive, device_id=device.pk, endpoint_key="admin-ok", parameters={}, reason="admin here",
        )
        self.assertEqual(services.publish_command(world.olive, admin_command.pk).status, "published")
        services.declare_endpoint(
            world.olive, device_id=home.pk, endpoint_key="owner-only", parameter_schema={"fields": {}},
            min_tier="tenant_owner", ack_timeout_seconds=30, active=True,
        )
        home_command = services.draft_command(
            world.olive, device_id=home.pk, endpoint_key="owner-only", parameters={}, reason="owns this tenant",
        )
        self.assertEqual(services.publish_command(world.olive, home_command.pk).status, "published")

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


@override_settings(CANOPY_HOST=HOST, ALLOWED_HOSTS=[HOST, "localhost", "127.0.0.1"])
class GrafanaRemovalTests(TestCase):
    def test_retired_grafana_urls_redirect_to_metrics(self):
        world = World()
        self.client.force_login(world.olive)
        self.assertFalse(hasattr(services, "generate_grafana"))
        for path in ("/observe/telemetry/grafana/", "/observe/telemetry/grafana/download/", "/grafana/"):
            with self.subTest(path=path):
                response = self.client.get(path, HTTP_HOST=HOST)
                self.assertRedirects(response, "/configure/telemetry/metrics/", fetch_redirect_response=False)
        posted = self.client.post("/observe/telemetry/grafana/download/", HTTP_HOST=HOST)
        self.assertRedirects(posted, "/configure/telemetry/metrics/", fetch_redirect_response=False)
        self.assertNotContains(self.client.get("/configure/telemetry/metrics/", HTTP_HOST=HOST), "Download dashboards")


def _measure(sensor_id, twin_id, metric, value, *, age="0 seconds"):
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO telemetry_measurement (sensor_id, metric, ts, twin_id, value)
               VALUES (%s, %s, now() - %s::interval, %s, %s)""",
            [sensor_id, metric, age, twin_id, value],
        )


def _force_sensor(device, twin, key, sensor_id):
    """Insert a sensor at an id from the device sequence, then keep the sensor sequence ahead of it."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO registry_sensor (id, device_id, twin_id, key)
            OVERRIDING SYSTEM VALUE
            VALUES (%s, %s, %s, %s)
            """,
            [sensor_id, device.pk, twin.pk, key],
        )
        cursor.execute(
            "SELECT setval(pg_get_serial_sequence('registry_sensor', 'id'), (SELECT MAX(id) FROM registry_sensor))"
        )


def _draft_snapshot(owner, device):
    services.declare_endpoint(
        owner, device_id=device.pk, endpoint_key="set-point", parameter_schema={"fields": {}},
        min_tier="tenant_admin", ack_timeout_seconds=30, active=True,
    )
    return services.draft_command(
        owner, device_id=device.pk, endpoint_key="set-point", parameters={}, reason="compare readings",
    ).pre_state_snapshot


class TelemetryScopeTests(TestCase):
    def test_pre_state_uses_this_devices_sensors_when_ids_overlap_across_sites(self):
        world = World()
        _gateway, north, north_twin = _plant(world.olive, world.loc_north)
        south_gateway = services.create_gateway(world.olive, location_id=world.loc_south.pk, identifier="gw-south")
        south = services.create_device(
            world.olive, device_type_key="meter", gateway_id=south_gateway.pk,
            identifier="dev-south", control_enabled=True,
        )
        south_twin = services.create_twin(world.olive, location_id=world.loc_south.pk, label="South twin")
        _force_sensor(south, south_twin, "temp", north.pk)
        _measure(north.pk, south_twin.pk, "temp", 999)
        _measure(north.pk, south_twin.pk, "leak", 7)
        north_sensor = services.create_sensor(world.olive, device_id=north.pk, key="temp", twin_id=north_twin.pk)
        self.assertNotEqual(north_sensor.pk, north.pk)
        _measure(north_sensor.pk, north_twin.pk, "temp", 21.5, age="5 minutes")
        snapshot = _draft_snapshot(world.olive, north)
        self.assertEqual(set(snapshot), {"temp"})
        self.assertEqual(float(snapshot["temp"]["value"]), 21.5)

    def test_pre_state_uses_this_devices_sensors_when_ids_overlap_across_tenants(self):
        world = World()
        _gateway, device, twin = _plant(world.olive, world.loc_north)
        globex, gina, _root = world.second_tenant()
        from apps.locations import services as locations
        site = locations.create_site(gina, globex, "production_site", name="Globex North", **ADDRESS)
        gateway = services.create_gateway(gina, location_id=site.pk, identifier="gw-g")
        other = services.create_device(
            gina, device_type_key="meter", gateway_id=gateway.pk, identifier="dev-g", control_enabled=True,
        )
        other_twin = services.create_twin(gina, location_id=site.pk, label="Globex twin")
        _force_sensor(other, other_twin, "temp", device.pk)
        _measure(device.pk, other_twin.pk, "temp", 999)
        _measure(device.pk, other_twin.pk, "leak", 7)
        sensor = services.create_sensor(world.olive, device_id=device.pk, key="temp", twin_id=twin.pk)
        self.assertNotEqual(sensor.pk, device.pk)
        _measure(sensor.pk, twin.pk, "temp", 18.25, age="5 minutes")
        snapshot = _draft_snapshot(world.olive, device)
        self.assertEqual(set(snapshot), {"temp"})
        self.assertEqual(float(snapshot["temp"]["value"]), 18.25)


class NotificationScopeTests(TestCase):
    def test_a_foreign_target_is_rejected_and_stays_out_of_the_bundle(self):
        world = World()
        _gateway, _device, twin = _plant(world.olive, world.loc_north)
        services.create_metric(world.olive, device_type_key="meter", key="temp", unit="C")
        threshold = services.set_threshold(
            world.olive, twin_id=twin.pk, metric_key="temp", lower=1, upper=9,
        )
        globex, gina, _root = world.second_tenant()
        foreign = services.create_notification_target(
            gina, tenant_id=globex.pk, address="pager@globex.example",
        )
        with self.assertRaises(services.Missing):
            services.route_threshold(world.olive, threshold_id=threshold.pk, target_id=foreign.pk)
        with self.assertRaises(services.Missing):
            services.create_notification_target(
                world.olive, tenant_id=globex.pk, address="olive@acme.example",
            )
        self.assertEqual(NotificationRoute.objects.count(), 0)
        own = services.create_notification_target(
            world.olive, tenant_id=world.acme.pk, address="ops@acme.example",
        )
        services.route_threshold(world.olive, threshold_id=threshold.pk, target_id=own.pk)
        routed = [route.target.address for route in services.list_routes(world.olive)]
        self.assertEqual(routed, ["ops@acme.example"])
        self.assertNotIn("pager@globex.example", routed)


@override_settings(CANOPY_HOST=HOST, ALLOWED_HOSTS=[HOST, "localhost", "127.0.0.1"])
class TenantLocalEditTests(TestCase):
    """A person who can write two tenants still cannot carry one tenant's registry into the other."""

    def test_a_multi_tenant_operator_keeps_edits_routes_and_credentials_in_the_owning_tenant(self):
        world = World()
        self.client.force_login(world.olive)
        gateway, device, twin = _plant(world.olive, world.loc_north)
        services.create_metric(world.olive, device_type_key="meter", key="temp", unit="C")
        threshold = services.set_threshold(
            world.olive, twin_id=twin.pk, metric_key="temp", lower=1, upper=9,
        )
        target = services.create_notification_target(
            world.olive, tenant_id=world.acme.pk, address="ops@acme.example",
        )
        route = services.route_threshold(
            world.olive, threshold_id=threshold.pk, target_id=target.pk,
        )
        services.issue_device_credential(world.olive, device.pk)
        credential = DeviceCredential.objects.get(device=device).credential_digest
        services.create_webhook_source(world.olive, device_id=device.pk, source_key="north-hook")
        webhook = WebhookSource.objects.get(device=device).verification_digest
        services.declare_endpoint(
            world.olive, device_id=device.pk, endpoint_key="set-point",
            parameter_schema={"fields": {}}, min_tier="tenant_admin",
            ack_timeout_seconds=30, active=True,
        )
        command = services.draft_command(
            world.olive, device_id=device.pk, endpoint_key="set-point", parameters={}, reason="hold",
        )
        audits = list(
            ControlCommandAudit.objects.filter(command_id=command.pk).values_list("pk", flat=True)
        )
        self.assertTrue(audits)

        from apps.access import services as access
        from apps.locations import services as locations
        globex, gina, groot = world.second_tenant()
        access.invite_member(gina, globex, world.olive.email, world.olive.name)
        access.grant_role(gina, world.olive, groot, "agora.tenant_admin")
        site = locations.create_site(gina, globex, "production_site", name="Globex North", **ADDRESS)
        other_gateway = services.create_gateway(world.olive, location_id=site.pk, identifier="gw-g")
        other_twin = services.create_twin(world.olive, location_id=site.pk, label="Globex twin")
        other_threshold = services.set_threshold(
            world.olive, twin_id=other_twin.pk, metric_key="temp", lower=1, upper=9,
        )
        other_target = services.create_notification_target(
            world.olive, tenant_id=globex.pk, address="pager@globex.example",
        )
        services.route_threshold(
            world.olive, threshold_id=other_threshold.pk, target_id=other_target.pk,
        )
        bound = {loc.pk for loc in services.actor_locations(world.olive)}
        self.assertIn(world.loc_south.pk, bound)
        self.assertIn(site.pk, bound)

        moved = services.update_twin(
            world.olive, twin.pk, location_id=world.loc_south.pk, label="North twin",
            code="tank-1", kind="tank", description="Glycol loop", active=True,
        )
        self.assertEqual(moved.location_id, world.loc_south.pk)
        self.assertEqual(NotificationTarget.objects.get(pk=target.pk).tenant_id, world.acme.pk)
        self.assertEqual(
            {row.target.address for row in services.list_routes(world.olive)},
            {"ops@acme.example", "pager@globex.example"},
        )

        refused_twin = self.client.post(
            f"/registry/twins/{twin.pk}/edit",
            {
                "location_id": str(site.pk), "code": "stolen", "label": "Moved",
                "kind": "tank", "description": "crossed", "active_present": "1", "active": "on",
            },
            HTTP_HOST=HOST,
        )
        self.assertContains(refused_twin, "tenant_mismatch", status_code=400)
        twin.refresh_from_db()
        self.assertEqual((twin.location_id, twin.code, twin.label), (world.loc_south.pk, "tank-1", "North twin"))
        self.assertEqual(NotificationRoute.objects.get(pk=route.pk).target_id, target.pk)
        self.assertEqual(NotificationTarget.objects.get(pk=target.pk).tenant_id, world.acme.pk)

        south = services.create_gateway(world.olive, location_id=world.loc_south.pk, identifier="gw-south")
        moved_device = services.update_device(
            world.olive, device.pk, name="North meter", device_type_key="meter", gateway_id=south.pk,
            transport="mqtt", offline_timeout_minutes=None, control_enabled=True, active=True,
        )
        self.assertEqual(moved_device.gateway_id, south.pk)
        self.assertEqual(DeviceCredential.objects.get(device=device).credential_digest, credential)
        self.assertEqual(WebhookSource.objects.get(device=device).verification_digest, webhook)
        self.assertEqual(ControlCommand.objects.get(pk=command.pk).device_id, device.pk)

        refused_device = self.client.post(
            f"/registry/devices/{device.pk}/edit",
            {
                "name": "Stolen meter", "device_type": "meter", "gateway_id": other_gateway.pk,
                "transport": "mqtt", "offline_timeout_minutes": "5",
                "active_present": "1", "active": "on", "control_enabled_present": "1", "control_enabled": "on",
            },
            HTTP_HOST=HOST,
        )
        self.assertContains(refused_device, "tenant_mismatch", status_code=400)
        device.refresh_from_db()
        self.assertEqual(device.gateway_id, south.pk)
        self.assertEqual(device.name, "North meter")
        self.assertEqual(DeviceCredential.objects.get(device=device).credential_digest, credential)
        self.assertEqual(WebhookSource.objects.get(device=device).verification_digest, webhook)
        self.assertEqual(ControlCommand.objects.get(pk=command.pk).device_id, device.pk)
        self.assertEqual(ControlCommand.objects.get(pk=command.pk).status, "draft")
        self.assertEqual(
            list(ControlCommandAudit.objects.filter(command_id=command.pk).values_list("pk", flat=True)),
            audits,
        )

        # The row an older twin update left behind: the twin sits in the other tenant
        # and the route still names the original target. Listing requires the match.
        Twin.objects.filter(pk=twin.pk).update(location_id=site.pk)
        self.assertEqual(NotificationTarget.objects.get(pk=target.pk).tenant_id, world.acme.pk)
        self.assertEqual(NotificationRoute.objects.filter(pk=route.pk).count(), 1)
        self.assertEqual(
            {row.target.address for row in services.list_routes(world.olive)},
            {"pager@globex.example"},
        )


class CanopyRoleScopeTests(TestCase):
    def test_an_owner_who_is_a_site_manager_elsewhere_stays_in_the_owner_scope(self):
        world = World()
        _gateway, acme_device, acme_twin = _plant(world.olive, world.loc_north)
        services.issue_device_credential(world.olive, acme_device.pk)
        services.create_metric(world.olive, device_type_key="meter", key="temp", unit="C")
        acme_threshold = services.set_threshold(
            world.olive, twin_id=acme_twin.pk, metric_key="temp", lower=1, upper=9,
        )
        acme_target = services.create_notification_target(
            world.olive, tenant_id=world.acme.pk, address="ops@acme.example",
        )
        services.route_threshold(
            world.olive, threshold_id=acme_threshold.pk, target_id=acme_target.pk,
        )
        services.declare_endpoint(
            world.olive, device_id=acme_device.pk, endpoint_key="set-point",
            parameter_schema={"fields": {}}, min_tier="tenant_admin",
            ack_timeout_seconds=30, active=True,
        )
        acme_draft = services.draft_command(
            world.olive, device_id=acme_device.pk, endpoint_key="set-point",
            parameters={}, reason="acme draft",
        )

        globex, gina, _root = world.second_tenant()
        from apps.access import services as access
        from apps.access.resolver import AccessResolver
        from apps.locations import services as locations
        access.invite_member(gina, globex, world.olive.email, world.olive.name)
        site = locations.create_site(gina, globex, "production_site", name="Globex North", **ADDRESS)
        access.grant_role(gina, world.olive, site.node, "agora.site_manager")
        # The highest role anywhere is still tenant owner, and the site-manager
        # grant still carries update at that site. Neither one opens Canopy there.
        self.assertEqual(AccessResolver().access_for(world.olive.pk)[0], "tenant_owner")
        self.assertTrue(access.can(world.olive, globex, "data.update", site.node))

        gateway = services.create_gateway(gina, location_id=site.pk, identifier="gw-g")
        device = services.create_device(
            gina, device_type_key="meter", gateway_id=gateway.pk, identifier="dev-g", control_enabled=True,
        )
        twin = services.create_twin(gina, location_id=site.pk, label="Globex twin")
        services.create_sensor(gina, device_id=device.pk, key="temp", twin_id=twin.pk)
        services.issue_device_credential(gina, device.pk)
        before = DeviceCredential.objects.get(device=device).credential_digest
        globex_threshold = services.set_threshold(
            gina, twin_id=twin.pk, metric_key="temp", lower=1, upper=9,
        )
        foreign = services.create_notification_target(
            gina, tenant_id=globex.pk, address="pager@globex.example",
        )
        services.route_threshold(gina, threshold_id=globex_threshold.pk, target_id=foreign.pk)
        services.declare_endpoint(
            gina, device_id=device.pk, endpoint_key="set-point",
            parameter_schema={"fields": {}}, min_tier="tenant_admin",
            ack_timeout_seconds=30, active=True,
        )
        draft = services.draft_command(
            gina, device_id=device.pk, endpoint_key="set-point", parameters={}, reason="globex draft",
        )

        self.assertEqual({row.identifier for row in services.list_devices(world.olive)}, {"dev-1"})
        self.assertEqual({row.identifier for row in services.list_gateways(world.olive)}, {"gw-1"})
        self.assertNotIn(twin.pk, {row.pk for row in services.list_twins(world.olive)})
        self.assertEqual(services.measurements(world.olive, acme_twin.pk), [])
        with self.assertRaises(services.Missing):
            services.measurements(world.olive, twin.pk)
        bound = {loc.pk for loc in services.actor_locations(world.olive)}
        self.assertIn(world.loc_north.pk, bound)
        self.assertNotIn(site.pk, bound)
        self.assertEqual({row.pk for row in services.list_commands(world.olive)}, {acme_draft.pk})

        files = services.broker_files(world.olive)
        self.assertIn("dev-1~1", files["passwd"])
        self.assertNotIn("dev-g~1", files["passwd"])
        self.assertNotIn("dev-g", files["acl"])
        labels = {row.label for row in services.list_twins(world.olive)}
        self.assertIn("North twin", labels)
        self.assertNotIn("Globex twin", labels)
        addresses = {row.address for row in services.list_notification_targets(world.olive)}
        self.assertIn("ops@acme.example", addresses)
        self.assertNotIn("pager@globex.example", addresses)

        with self.assertRaises(services.Missing):
            services.create_gateway(world.olive, location_id=site.pk, identifier="gw-olive")
        with self.assertRaises(services.Missing):
            services.issue_device_credential(world.olive, device.pk)
        self.assertEqual(DeviceCredential.objects.get(device=device).credential_digest, before)
        with self.assertRaises(services.Missing):
            services.cancel_command(world.olive, draft.pk)
        self.assertEqual(ControlCommand.objects.get(pk=draft.pk).status, "draft")
        with self.assertRaises(services.Missing):
            services.create_notification_target(
                world.olive, tenant_id=globex.pk, address="olive@acme.example",
            )
        listed = {row.address for row in services.list_notification_targets(world.olive)}
        self.assertIn("ops@acme.example", listed)
        self.assertNotIn("pager@globex.example", listed)
        self.assertEqual({tenant.pk for tenant in services.actor_tenants(world.olive)}, {world.acme.pk})

        south = services.create_gateway(world.olive, location_id=world.loc_south.pk, identifier="gw-south")
        self.assertEqual(south.location_id, world.loc_south.pk)
        cancelled = services.cancel_command(world.olive, acme_draft.pk)
        self.assertEqual(cancelled.status, "cancelled")
        admin = member(world.olive, world.acme, "ada@acme.example", (world.acme_root, "agora.tenant_admin"))
        self.assertIn("dev-1", {row.identifier for row in services.list_devices(admin)})
        self.assertNotIn("dev-g", {row.identifier for row in services.list_devices(admin)})
        self.assertIn(world.acme.pk, {tenant.pk for tenant in services.actor_tenants(admin)})
        self.assertNotIn(globex.pk, {tenant.pk for tenant in services.actor_tenants(admin)})


_CSRF = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
STACK_CANOPY = "canopy.acme.jstem.io"
STACK_AGORA = "agora.acme.jstem.io"
BARE_CANOPY = "canopy.jstem.io"
BARE_AGORA = "agora.jstem.io"


def _csrf(response):
    match = _CSRF.search(response.content.decode())
    if match is None:
        raise AssertionError(response.status_code)
    return match.group(1)


def _browser_sends(cookie, host):
    domain = cookie["domain"].lstrip(".")
    if not domain:
        return cookie["origin"] == host
    return host == domain or host.endswith("." + domain)


class Browser:
    """A client that sends a cookie only when a browser would send it to that host."""

    def __init__(self):
        self.client = Client(enforce_csrf_checks=True)
        self._jar = []

    def _send(self, host):
        self.client.cookies.clear()
        for cookie in self._jar:
            if _browser_sends(cookie, host.lower()):
                self.client.cookies[cookie["key"]] = cookie["value"]

    def _keep(self, response, host):
        for morsel in response.cookies.values():
            domain = (morsel["domain"] or "").lower()
            self._jar = [
                cookie for cookie in self._jar
                if not (cookie["key"] == morsel.key and cookie["domain"] == domain)
            ]
            self._jar.append({
                "key": morsel.key, "value": morsel.value, "domain": domain, "origin": host.lower(),
            })

    def get(self, path, host):
        self._send(host)
        response = self.client.get(path, HTTP_HOST=host)
        self._keep(response, host)
        return response

    def post(self, path, data, host):
        self._send(host)
        response = self.client.post(path, data, HTTP_HOST=host)
        self._keep(response, host)
        return response

    def sign_in(self, email, host):
        page = self.get("/login/", host)
        return self.post(
            "/login/",
            {"email": email, "password": PASSWORD, "csrfmiddlewaretoken": _csrf(page)},
            host,
        )


@override_settings(
    CANOPY_HOST=STACK_CANOPY,
    ALLOWED_HOSTS=[STACK_CANOPY, STACK_AGORA, "localhost", "testserver"],
    SESSION_COOKIE_DOMAIN=".acme.jstem.io",
    CSRF_COOKIE_DOMAIN=".acme.jstem.io",
)
class SharedSessionTests(TestCase):
    def test_owner_and_admin_cross_both_doors_and_a_site_manager_does_not(self):
        world = World()
        admin = member(world.olive, world.acme, "ada@acme.example", (world.acme_root, "agora.tenant_admin"))
        manager = member(world.olive, world.acme, "sam@acme.example", (world.north, "agora.site_manager"))

        from_agora = Browser()
        self.assertEqual(from_agora.sign_in(world.olive.email, STACK_AGORA).status_code, 302)
        session = next(cookie for cookie in from_agora._jar if cookie["key"] == "sessionid")
        csrf_cookie = next(cookie for cookie in from_agora._jar if cookie["key"] == "csrftoken")
        self.assertIn("acme.jstem.io", session["domain"])
        self.assertIn("acme.jstem.io", csrf_cookie["domain"])
        canopy = from_agora.get("/administration/gateways/view", STACK_CANOPY)
        self.assertContains(canopy, "Add gateway")
        created = from_agora.post(
            "/registry/gateways/",
            {
                "location_id": str(world.loc_north.pk), "identifier": "from-agora", "registry_page": "1",
                "csrfmiddlewaretoken": _csrf(canopy),
            },
            STACK_CANOPY,
        )
        self.assertRedirects(created, "/monitor/telemetry/gateways/", fetch_redirect_response=False)
        gateway, = services.list_gateways(world.olive)
        self.assertEqual(gateway.identifier, "from-agora")
        self.assertContains(from_agora.get(created.url + "?q=from-agora", STACK_CANOPY), "from-agora")
        self.assertNotContains(from_agora.get(created.url + "?q=no-match", STACK_CANOPY), "from-agora")
        detail = from_agora.get(f"/registry/gateways/{gateway.pk}/", STACK_CANOPY)
        self.assertContains(detail, gateway.identifier)
        self.assertContains(detail, world.loc_north.name)
        for section in ("device-types", "devices", "twins", "sensors"):
            with self.subTest(section=section):
                self.assertContains(from_agora.get(f"/registry/{section}/view", STACK_CANOPY), "Manage")

        from_canopy = Browser()
        self.assertEqual(from_canopy.sign_in(world.olive.email, STACK_CANOPY).status_code, 302)
        agora = from_canopy.get("/", STACK_AGORA)
        self.assertContains(agora, 'title="Users"')
        self.assertNotContains(agora, "Add gateway")
        self.assertEqual(from_canopy.post(
            "/logout/", {"csrfmiddlewaretoken": _csrf(agora)}, STACK_AGORA,
        ).status_code, 302)

        admin_canopy = Browser()
        self.assertEqual(admin_canopy.sign_in(admin.email, STACK_CANOPY).status_code, 302)
        self.assertContains(admin_canopy.get("/", STACK_CANOPY), "Canopy")
        self.assertEqual(admin_canopy.get("/", STACK_AGORA).status_code, 200)
        admin_agora = Browser()
        self.assertEqual(admin_agora.sign_in(admin.email, STACK_AGORA).status_code, 302)
        self.assertEqual(admin_agora.get("/", STACK_CANOPY).status_code, 200)

        turned_away = Browser()
        self.assertEqual(turned_away.sign_in(manager.email, STACK_AGORA).status_code, 302)
        self.assertEqual(turned_away.get("/", STACK_CANOPY).status_code, 403)
        self.assertEqual(turned_away.get("/", STACK_AGORA).status_code, 200)
        other_way = Browser()
        self.assertEqual(other_way.sign_in(manager.email, STACK_CANOPY).status_code, 302)
        self.assertEqual(other_way.get("/", STACK_CANOPY).status_code, 403)
        self.assertEqual(other_way.get("/", STACK_AGORA).status_code, 200)


@override_settings(
    CANOPY_HOST=BARE_CANOPY,
    ALLOWED_HOSTS=[BARE_CANOPY, BARE_AGORA, "localhost", "testserver"],
    SESSION_COOKIE_DOMAIN=None,
    CSRF_COOKIE_DOMAIN=None,
)
class HostOnlySessionTests(TestCase):
    def test_a_host_only_cookie_does_not_open_the_other_door(self):
        world = World()
        from_canopy = Browser()
        signed = from_canopy.sign_in(world.olive.email, BARE_CANOPY)
        self.assertEqual(signed.status_code, 302)
        session = next(cookie for cookie in from_canopy._jar if cookie["key"] == "sessionid")
        self.assertEqual(session["domain"], "")
        agora = from_canopy.get("/", BARE_AGORA)
        self.assertEqual(agora.status_code, 302)
        self.assertIn("/login/", agora["Location"])

        from_agora = Browser()
        self.assertEqual(from_agora.sign_in(world.olive.email, BARE_AGORA).status_code, 302)
        canopy = from_agora.get("/", BARE_CANOPY)
        self.assertEqual(canopy.status_code, 302)
        self.assertIn("/login/", canopy["Location"])


@override_settings(CANOPY_HOST=HOST, ALLOWED_HOSTS=[HOST, "localhost", "127.0.0.1"])
class ParityEditorTests(TestCase):
    """Tranche 2: twin editor, device facets and transport, Minew list fields."""

    def test_the_twin_editor_saves_code_kind_and_description_and_keeps_bounds(self):
        world = World()
        self.client.force_login(world.olive)
        _gateway, device, twin = _plant(world.olive, world.loc_north)
        services.create_sensor(world.olive, device_id=device.pk, key="temp", twin_id=twin.pk)
        services.create_metric(world.olive, device_type_key="meter", key="temp", unit="C")
        saved = self.client.post(
            f"/registry/twins/{twin.pk}/edit",
            {
                "location_id": str(world.loc_north.pk), "code": "tank-1", "label": "North tank",
                "kind": "tank", "description": "Glycol loop", "active_present": "1", "active": "on",
            },
            HTTP_HOST=HOST,
        )
        self.assertRedirects(saved, f"/monitor/telemetry/twins/{twin.pk}/", fetch_redirect_response=False)
        detail = self.client.get(f"/registry/twins/{twin.pk}/", HTTP_HOST=HOST)
        self.assertContains(detail, "tank-1")
        self.assertContains(detail, "North tank")
        self.assertContains(detail, "Glycol loop")
        self.assertContains(detail, "dev-1 · temp")
        self.assertEqual(self.client.post(
            "/registry/thresholds/",
            {
                "twin_id": twin.pk, "metric_key": "temp", "lower": "1", "upper": "9",
                "return_detail": "1",
            },
            HTTP_HOST=HOST,
        ).status_code, 302)
        detail = self.client.get(saved["Location"], HTTP_HOST=HOST)
        self.assertContains(detail, "temp")
        self.assertContains(detail, "1")
        self.assertContains(detail, "9")
        moved = self.client.post(
            f"/registry/twins/{twin.pk}/edit",
            {
                "location_id": str(world.loc_south.pk), "code": "tank-1", "label": "North tank",
                "kind": "tank", "description": "Glycol loop", "active_present": "1", "active": "on",
            },
            HTTP_HOST=HOST,
        )
        self.assertContains(moved, "location_mismatch", status_code=400)

    def test_device_transport_and_sensor_facet_follow_the_family_role(self):
        world = World()
        self.client.force_login(world.olive)
        gateway, device, twin = _plant(world.olive, world.loc_north)
        family = services.list_device_types(world.olive)[0]
        edited = self.client.post(
            f"/registry/device-types/{family.pk}/edit",
            {
                "label": "Meter", "role": "sensor", "default_transport": "webhook",
                "offline_timeout_minutes": "20", "topic_template": "canopy/dev/{identifier}/up",
                "active_present": "1", "active": "on",
            },
            HTTP_HOST=HOST,
        )
        self.assertRedirects(edited, f"/monitor/telemetry/device-types/{family.pk}/", fetch_redirect_response=False)
        page = self.client.get(edited["Location"], HTTP_HOST=HOST)
        self.assertContains(page, "Webhook")
        self.assertContains(page, "canopy/dev/{identifier}/up")
        saved = self.client.post(
            f"/registry/devices/{device.pk}/edit",
            {
                "name": "North meter", "device_type": "meter", "gateway_id": gateway.pk,
                "transport": "webhook", "offline_timeout_minutes": "5",
                "active_present": "1", "active": "on", "control_enabled_present": "1",
            },
            HTTP_HOST=HOST,
        )
        self.assertRedirects(saved, f"/monitor/telemetry/devices/{device.pk}/", fetch_redirect_response=False)
        detail = self.client.get(saved["Location"], HTTP_HOST=HOST)
        self.assertContains(detail, "North meter")
        self.assertContains(detail, "canopy/dev/dev-1/up")
        self.assertContains(detail, "Gateway facet")
        self.assertContains(detail, "Add sensor facet")
        added = self.client.post(
            "/registry/sensors/",
            {
                "device_id": device.pk, "key": "temp", "twin_id": twin.pk,
                "return_detail": "1", "detail_pk": device.pk,
            },
            HTTP_HOST=HOST,
        )
        self.assertRedirects(added, f"/monitor/telemetry/devices/{device.pk}/", fetch_redirect_response=False)
        self.assertContains(self.client.get(added["Location"], HTTP_HOST=HOST), "temp")
        south = services.create_twin(world.olive, location_id=world.loc_south.pk, label="South twin")
        sensor = services.list_sensors(world.olive)[0]
        refused = self.client.post(
            f"/registry/devices/{device.pk}/rebind",
            {"sensor_id": sensor.pk, "twin_id": south.pk},
            HTTP_HOST=HOST,
        )
        self.assertContains(refused, "location_mismatch", status_code=400)
        narrowed = self.client.post(
            f"/registry/device-types/{family.pk}/edit",
            {
                "label": "Meter", "role": "gateway", "default_transport": "mqtt",
                "offline_timeout_minutes": "15", "topic_template": "canopy/dev/{identifier}/up",
                "active_present": "1",
            },
            HTTP_HOST=HOST,
        )
        self.assertContains(narrowed, "role_mismatch", status_code=400)
        services.create_device_type(
            world.olive, key="relay", label="Relay", role="gateway",
            topic_template="canopy/gw/{identifier}/status",
        )
        relay = services.create_device(
            world.olive, device_type_key="relay", gateway_id=gateway.pk, identifier="gw-dev",
        )
        blocked = self.client.get(f"/registry/devices/{relay.pk}/", HTTP_HOST=HOST)
        self.assertContains(blocked, "no sensor facet")
        stolen = self.client.post(
            f"/registry/devices/{relay.pk}/rebind",
            {"sensor_id": sensor.pk, "twin_id": twin.pk},
            HTTP_HOST=HOST,
        )
        self.assertContains(stolen, "That record is not available.", status_code=400)
        denied = self.client.post(
            "/registry/sensors/",
            {"device_id": relay.pk, "key": "temp", "return_detail": "1", "detail_pk": relay.pk},
            HTTP_HOST=HOST,
        )
        self.assertContains(denied, "role_mismatch", status_code=400)
        overlap = self.client.post(
            "/registry/device-types/",
            {
                "key": "other", "label": "Other", "role": "sensor", "default_transport": "mqtt",
                "offline_timeout_minutes": "15", "topic_template": "canopy/{identifier}/#",
                "registry_page": "1",
            },
            HTTP_HOST=HOST,
        )
        self.assertContains(overlap, "topic_isolation", status_code=400)

    def test_the_gateway_list_shows_minew_fields_and_sorts_without_an_editor(self):
        world = World()
        self.client.force_login(world.olive)
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="gw-b",
            hostname="gw-b.lab", zone="Shipping", name="Beta",
        )
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="gw-a",
            hostname="gw-a.lab", zone="Warehouse", name="Alpha",
        )
        listed = self.client.get("/administration/gateways/view", HTTP_HOST=HOST)
        self.assertContains(listed, "Hostname")
        self.assertContains(listed, "Last seen")
        self.assertContains(listed, "gw-a.lab")
        self.assertContains(listed, "Warehouse")
        self.assertNotContains(listed, "Export")
        self.assertLess(listed.content.decode().find(">Alpha<"), listed.content.decode().find(">Beta<"))
        flipped = self.client.get(
            "/administration/gateways/view", {"sort": "zone", "dir": "asc"}, HTTP_HOST=HOST,
        )
        self.assertLess(flipped.content.decode().find(">Beta<"), flipped.content.decode().find(">Alpha<"))
        gateway = services.list_gateways(world.olive)[0]
        detail = self.client.get(f"/registry/gateways/{gateway.pk}/", HTTP_HOST=HOST)
        self.assertContains(detail, gateway.identifier)
        self.assertNotContains(detail, "Save gateway")
        narrowed = self.client.get(
            "/administration/gateways/view", {"q": "warehouse", "per_page": "25"},
            HTTP_HOST=HOST, HTTP_HX_REQUEST="true",
        )
        self.assertContains(narrowed, "gw-a.lab")
        self.assertNotContains(narrowed, "gw-b.lab")

    def test_gateway_search_keeps_sort_and_page_size_chosen_together(self):
        world = World()
        self.client.force_login(world.olive)
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="gw-z",
            hostname="gw-z.lab", zone="Warehouse", name="Alpha",
        )
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="gw-a",
            hostname="gw-a.lab", zone="Shipping", name="Beta",
        )
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="gw-c",
            hostname="other.example", zone="Warehouse", name="Gamma",
        )
        listed = self.client.get("/administration/gateways/view", HTTP_HOST=HOST)
        page = listed.content.decode()
        self.assertIn(
            'hx-include="#registry-table-sort, #registry-table-state input[name=per_page]"', page,
        )
        self.assertIn('hx-include="#registry-table-state"', page)
        self.assertIn('hx-include="#registry-table-state input[name=q], #registry-table-sort"', page)
        self.assertIn('name="sort" value="name"', page)
        self.assertLess(page.find(">Alpha<"), page.find(">Beta<"))
        others = self.client.get("/registry/device-types/view", HTTP_HOST=HOST)
        self.assertNotContains(others, "registry-table-state")

        by_host = self.client.get(
            "/administration/gateways/view",
            {"sort": "hostname", "dir": "asc", "per_page": "25"},
            HTTP_HOST=HOST, HTTP_HX_REQUEST="true",
        )
        host_body = by_host.content.decode()
        self.assertLess(host_body.find(">Beta<"), host_body.find(">Alpha<"))
        self.assertRegex(host_body, r'aria-sort="ascending">\s*<a[^>]+>\s*Hostname')
        self.assertEqual(host_body.count("aria-sort="), 1)

        sized = self.client.get(
            "/administration/gateways/view",
            {"q": "", "sort": "hostname", "dir": "asc", "per_page": "50"},
            HTTP_HOST=HOST, HTTP_HX_REQUEST="true",
        )
        sized_body = sized.content.decode()
        state = _registry_state(sized_body)
        self.assertEqual(state, {"q": "", "per_page": "50", "sort": "hostname", "dir": "asc"})
        self.assertNotIn('name="per_page" aria-label', sized_body)
        full_page = self.client.get(
            "/administration/gateways/view", {"per_page": "50"}, HTTP_HOST=HOST,
        )
        self.assertContains(full_page, 'value="50" selected')
        self.assertContains(full_page, 'data-variant="filter"')
        self.assertNotIn("registry-search", sized_body)
        self.assertLess(sized_body.find(">Beta<"), sized_body.find(">Alpha<"))

        found = self.client.get(
            "/administration/gateways/view",
            {"q": ".lab", "sort": state["sort"], "dir": state["dir"], "per_page": state["per_page"]},
            HTTP_HOST=HOST, HTTP_HX_REQUEST="true",
        )
        found_body = found.content.decode()
        beta = found_body.find(">Beta<")
        alpha = found_body.find(">Alpha<")
        self.assertGreaterEqual(beta, 0)
        self.assertLess(beta, alpha)
        self.assertNotContains(found, ">Gamma<")
        self.assertRegex(found_body, r'aria-sort="ascending">\s*<a[^>]+>\s*Hostname')
        self.assertEqual(found_body.count("aria-sort="), 1)
        self.assertEqual(
            _registry_state(found_body),
            {"q": ".lab", "per_page": "50", "sort": "hostname", "dir": "asc"},
        )

    def test_a_gateway_page_past_the_end_falls_back_and_keeps_the_filter(self):
        world = World()
        self.client.force_login(world.olive)
        for number in range(26):
            services.create_gateway(
                world.olive, location_id=world.loc_north.pk, identifier=f"batch-{number:02d}",
                hostname=f"batch{number:02d}.lab", name=f"Batch {number:02d}",
            )
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="other-gw",
            hostname="other.example", name="Other",
        )
        response = self.client.get(
            "/administration/gateways/view",
            {"q": "batch", "sort": "name", "dir": "asc", "per_page": "25", "page": "9"},
            HTTP_HOST=HOST, HTTP_HX_REQUEST="true",
        )
        body = response.content.decode()
        self.assertContains(response, ">Batch 25<")
        self.assertNotContains(response, ">Batch 00<")
        self.assertNotContains(response, ">Other<")
        self.assertIn('id="registry-table-page" name="page" value="2"', body)
        self.assertEqual(
            _registry_state(body),
            {"q": "batch", "per_page": "25", "sort": "name", "dir": "asc"},
        )
        self.assertIn("26–26 of 26", body)


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(
    ALLOWED_HOSTS=["localhost"],
    CANOPY_HOST="localhost",
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
)
class CanopyHostBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """Signed-in Canopy host: legacy paths still open, and bare names reverse to Observe."""

    def test_legacy_paths_resolve_and_observe_names_reverse(self):
        from playwright.sync_api import expect, sync_playwright

        legacy = (
            reverse("legacy_admin_gateways_view", urlconf="apps.canopy.host_urls"),
            reverse("legacy_canopy_registry", args=["devices"], urlconf="apps.canopy.host_urls"),
            reverse("legacy_broker", urlconf="apps.canopy.host_urls"),
        )
        observe = (
            reverse("admin_gateways_view", urlconf="apps.canopy.host_urls"),
            reverse("canopy_registry", args=["devices"], urlconf="apps.canopy.host_urls"),
            reverse("broker", urlconf="apps.canopy.host_urls"),
            reverse("home", urlconf="apps.canopy.host_urls"),
        )
        self.assertEqual(legacy, ("/administration/gateways/view", "/registry/devices/view", "/broker/"))
        self.assertEqual(observe[:3], (
            "/monitor/telemetry/gateways/",
            "/monitor/telemetry/devices/",
            "/observe/connections/broker/",
        ))
        fixture = World()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page()
            account.goto(self.live_server_url + "/")
            expect(account).to_have_url(f"{self.live_server_url}/login/?next=/")
            account.get_by_role("textbox", name="Email").fill(fixture.olive.email)
            account.locator('input[name="password"]').fill(PASSWORD)
            account.get_by_role("button", name="Sign in", exact=True).click()
            expect(account.locator(".shell-sidebar")).to_be_visible()
            for path in (*legacy, *observe):
                with self.subTest(path=path):
                    self.assertEqual(account.goto(f"{self.live_server_url}{path}").status, 200)
                    expect(account.locator(".shell-sidebar")).to_be_visible()
            guest = browser.new_page()
            guest.goto(f"{self.live_server_url}{legacy[0]}")
            expect(guest.locator('input[name="password"]')).to_be_visible()
            expect(guest.locator(".shell-sidebar")).to_have_count(0)
            browser.close()


class ObserveGatewayTests(TestCase):
    def test_edit_and_confirmed_delete_in_shell(self):
        world = World()
        gateway = services.create_gateway(world.olive, location_id=world.loc_north.pk, identifier="observe-gw")
        detail = f"/monitor/telemetry/gateways/{gateway.pk}/"
        edit = f"/observe/registry/gateways/{gateway.pk}/edit"
        delete = f"/observe/registry/gateways/{gateway.pk}/delete"

        for path in (edit, delete):
            self.assertRedirects(self.client.get(path), f"/login/?next={path}", fetch_redirect_response=False)

        self.client.force_login(world.olive)
        detail_page = self.client.get(detail)
        self.assertContains(detail_page, "Edit gateway")
        self.assertContains(detail_page, "data-shell-detail")
        self.assertContains(self.client.get(edit), 'id="registry-detail"')
        self.assertContains(self.client.get(edit), "observe-gw")
        saved = self.client.post(edit, {"name": "Shipping gateway", "hostname": "gw.lab", "zone": "Shipping"})
        self.assertRedirects(saved, detail)
        self.assertContains(self.client.get(detail), "Shipping gateway")
        self.assertContains(self.client.get(delete), "Delete Shipping gateway?")
        self.assertContains(self.client.get(detail), "Shipping gateway")
        self.assertRedirects(self.client.post(delete), "/monitor/telemetry/gateways/")
        self.assertEqual(self.client.get(detail).status_code, 404)

    def test_slide_over_forms_name_their_mutation_urls(self):
        world = World()
        gateway = services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="slide-gw",
            hostname="slide.lab", name="Slide", zone="Warehouse",
        )
        self.client.force_login(world.olive)
        list_url = reverse("admin_gateways_view")
        detail_url = reverse("canopy_registry_detail", args=["gateways", gateway.pk])
        edit_url = reverse("observe_gateway_edit", args=[gateway.pk])
        delete_url = reverse("observe_gateway_delete", args=[gateway.pk])
        listed = self.client.get(list_url)
        self.assertContains(listed, 'id="shell-detail"')
        self.assertContains(listed, "View Slide")

        edit_action = _fragment_form_action(self.client.get(edit_url).content.decode())
        self.assertEqual(edit_action, edit_url)
        self.assertNotEqual(edit_action, list_url)
        self.assertTrue(edit_action.startswith("/"))
        saved = self.client.post(edit_action, {"name": "Renamed", "hostname": "slide.lab", "zone": "Shipping"})
        self.assertRedirects(saved, detail_url)
        gateway.refresh_from_db()
        self.assertEqual((gateway.name, gateway.zone), ("Renamed", "Shipping"))

        delete_action = _fragment_form_action(self.client.get(delete_url).content.decode())
        self.assertEqual(delete_action, delete_url)
        self.assertNotEqual(delete_action, list_url)
        self.assertTrue(delete_action.startswith("/"))
        self.assertRedirects(self.client.post(delete_action), list_url)
        self.assertEqual(self.client.get(detail_url).status_code, 404)

    def test_delete_refuses_a_gateway_with_a_device(self):
        world = World()
        gateway, _device, _twin = _plant(world.olive, world.loc_north)
        self.client.force_login(world.olive)
        response = self.client.post(f"/observe/registry/gateways/{gateway.pk}/delete")
        self.assertContains(response, "This gateway has dependent records.", status_code=400)

    def test_a_duplicate_hostname_is_refused_and_the_gateway_stays(self):
        world = World()
        self.client.force_login(world.olive)
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="alpha",
            hostname="taken.lab", name="Alpha", zone="Warehouse",
        )
        gateway = services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="taken.lab",
            hostname="keep.lab", name="Keep", zone="Shipping",
        )
        edit = f"/observe/registry/gateways/{gateway.pk}/edit"
        # A blank hostname is stored as the identifier, which collides with the other row.
        blank = self.client.post(edit, {"name": "Renamed", "hostname": "", "zone": "Warehouse"})
        self.assertContains(blank, "duplicate", status_code=400)
        gateway.refresh_from_db()
        self.assertEqual((gateway.name, gateway.hostname, gateway.zone), ("Keep", "keep.lab", "Shipping"))
        direct = self.client.post(edit, {"name": "Renamed", "hostname": "taken.lab", "zone": "Warehouse"})
        self.assertContains(direct, "duplicate", status_code=400)
        gateway.refresh_from_db()
        self.assertEqual((gateway.name, gateway.hostname, gateway.zone), ("Keep", "keep.lab", "Shipping"))

    def test_a_tenant_administrator_gets_no_maintenance_links_and_cannot_post(self):
        world = World()
        admin = member(world.olive, world.acme, "ada@acme.example", (world.acme_root, "agora.tenant_admin"))
        gateway = services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="observe-gw",
            hostname="gw.lab", name="North gateway", zone="Warehouse",
        )
        detail = f"/monitor/telemetry/gateways/{gateway.pk}/"
        edit = f"/observe/registry/gateways/{gateway.pk}/edit"
        delete = f"/observe/registry/gateways/{gateway.pk}/delete"
        self.client.force_login(admin)
        page = self.client.get(detail)
        self.assertContains(page, "observe-gw")
        self.assertNotContains(page, "Edit gateway")
        self.assertNotContains(page, "Delete gateway")
        self.assertEqual(self.client.get(edit).status_code, 404)
        self.assertEqual(self.client.get(delete).status_code, 404)
        edited = self.client.post(edit, {"name": "Stolen", "hostname": "stolen.lab", "zone": "Shipping"})
        self.assertEqual(edited.status_code, 404)
        self.assertEqual(self.client.post(delete).status_code, 404)
        gateway.refresh_from_db()
        self.assertEqual((gateway.name, gateway.hostname, gateway.zone), ("North gateway", "gw.lab", "Warehouse"))

        session = self.client.session
        session["breakglass"] = {"id": "bg", "at": int(time.time())}
        session.save()
        self.assertContains(self.client.get(detail), "Edit gateway")
        self.assertContains(self.client.get(detail), "Delete gateway")
        saved = self.client.post(edit, {"name": "Glass", "hostname": "glass.lab", "zone": "Shipping"})
        self.assertRedirects(saved, detail)
        gateway.refresh_from_db()
        self.assertEqual((gateway.name, gateway.hostname, gateway.zone), ("Glass", "glass.lab", "Shipping"))


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class ObserveGatewaySlideOverTests(StaticLiveServerTestCase, RealCommitTestCase):
    """Sidebar, gateway list, and slide-over: one mutation POST, then a separate list read."""

    def _open_gateways(self, playwright, email, list_path, posts):
        from playwright.sync_api import expect

        chrome = which("google-chrome") or which("google-chrome-stable")
        browser = playwright.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        page = browser.new_page()
        page.on("request", lambda request: posts.append((request.method, request.url)) if request.method == "POST" else None)
        page.goto(self.live_server_url + "/")
        page.get_by_role("textbox", name="Email").fill(email)
        page.locator('input[name="password"]').fill(PASSWORD)
        page.get_by_role("button", name="Sign in", exact=True).click()
        sidebar = page.locator(".shell-sidebar")
        expect(sidebar).to_be_visible()
        monitor = sidebar.locator('details:has(> summary[title="Monitor & Manage"])')
        monitor.locator(':scope > summary').click()
        monitor.locator('summary[title="Telemetry"]').click()
        monitor.locator(f'a[href="{list_path}"]').click()
        expect(page.locator("h1")).to_contain_text("Gateways")
        # The heading arrives with the HTML. The search form's HTMX listeners arrive with the defer script.
        page.wait_for_function(
            """() => {
              const form = document.querySelector("#registry-search")?.form;
              const data = form && form["htmx-internal-data"];
              return !!(data && data.initHash);
            }"""
        )
        posts.clear()
        return browser, page

    def test_sidebar_slide_over_posts_edit_and_delete(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="alpha-gw",
            hostname="alpha.lab", name="Alpha", zone="Warehouse",
        )
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="other-gw",
            hostname="other.example", name="Other", zone="Warehouse",
        )
        gateway = services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="slide-gw",
            hostname="slide.lab", name="Slide", zone="Warehouse",
        )
        edit_path = reverse("observe_gateway_edit", args=[gateway.pk])
        delete_path = reverse("observe_gateway_delete", args=[gateway.pk])
        list_path = reverse("admin_gateways_view")
        posts = []

        def kept(request, **expected):
            return (
                request.method == "GET"
                and request.headers.get("hx-request") == "true"
                and all(_query_has(request.url, key, value) for key, value in expected.items())
            )

        def controls_ready(page):
            page.wait_for_function(
                """() => {
                  const node = document.querySelector("#registry-results [hx-get]");
                  const data = node && node["htmx-internal-data"];
                  return !!(data && data.initHash);
                }"""
            )

        with sync_playwright() as playwright:
            browser, page = self._open_gateways(playwright, world.olive.email, list_path, posts)
            page.get_by_role("link", name="View Slide").click()
            detail = page.get_by_role("dialog", name="Gateways details")
            content = detail.locator(".shell-detail-content")
            expect(detail).to_be_visible()
            expect(content).to_contain_text("Slide")
            detail.get_by_role("button", name="Close detail").click()
            expect(detail).not_to_be_visible()
            self.assertEqual(posts, [])

            search = page.locator("#registry-search")
            with page.expect_response(lambda response: kept(response.request, q="lab")):
                search.fill("lab")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            controls_ready(page)
            with page.expect_response(lambda response: kept(response.request, q="lab", dir="desc")):
                page.locator("#registry-results thead").get_by_role("link", name=re.compile(r"Name")).click()
            expect(page.locator("#registry-results thead th[aria-sort]")).to_have_attribute("aria-sort", "descending")
            controls_ready(page)
            toolbar = page.locator(".list-toolbar")
            toolbar.get_by_role("combobox", name=re.compile("Rows per page")).click()
            with page.expect_response(lambda response: kept(response.request, q="lab", dir="desc", per_page="50")):
                page.get_by_role("option", name="50 rows", exact=True).click()
            expect(page.locator("#registry-results tbody tr").first).to_contain_text("Slide")
            controls_ready(page)

            page.get_by_role("link", name="View Slide").click()
            expect(detail).to_be_visible()
            content.get_by_role("link", name="Edit gateway").click()
            expect(content.get_by_role("button", name="Save gateway")).to_be_visible()
            edit_action = content.locator("form").evaluate("form => form.action")
            self.assertTrue(edit_action.endswith(edit_path), edit_action)
            self.assertNotIn(list_path, edit_action)
            content.locator('input[name="name"]').fill("Renamed")
            saved = dict(q="lab", sort="name", dir="desc", per_page="50", page="1")
            with page.expect_response(lambda response: kept(response.request, **saved)):
                content.get_by_role("button", name="Save gateway").click()
            expect(content).to_contain_text("Renamed")
            expect(search).to_have_value("lab")
            expect(page.locator(".list-toolbar select[name=per_page]")).to_have_value("50")
            expect(page.locator("#registry-results thead th[aria-sort]")).to_have_attribute("aria-sort", "descending")
            expect(page.locator("#registry-results tbody tr").first).to_contain_text("Renamed")
            expect(page.locator(".registry-table")).to_contain_text("Alpha")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            self.assertNotIn("q=", page.url)
            posts_after_save = len(posts)
            detail.get_by_role("button", name="Close detail").click()
            expect(detail).not_to_be_visible()
            self.assertEqual(len(posts), posts_after_save)

            with page.expect_response(lambda response: kept(response.request, q="lab", dir="asc")):
                page.locator("#registry-results thead").get_by_role("link", name=re.compile(r"Name")).click()
            controls_ready(page)
            with page.expect_response(lambda response: kept(response.request, q="lab", dir="asc", per_page="100")):
                page.locator(".list-toolbar select[name=per_page]").select_option("100")
            expect(page.locator("#registry-results tbody tr").first).to_contain_text("Alpha")
            controls_ready(page)
            page.get_by_role("link", name="View Renamed").click()
            expect(detail).to_be_visible()
            content.get_by_role("link", name="Delete gateway").click()
            expect(content.get_by_role("button", name="Delete gateway")).to_be_visible()
            delete_action = content.locator("form").evaluate("form => form.action")
            self.assertTrue(delete_action.endswith(delete_path), delete_action)
            self.assertNotIn(list_path, delete_action)
            removed = dict(q="lab", sort="name", dir="asc", per_page="100", page="1")
            with page.expect_response(lambda response: kept(response.request, **removed)):
                content.get_by_role("button", name="Delete gateway").click()
            expect(detail).not_to_be_visible()
            expect(search).to_have_value("lab")
            expect(page.locator(".list-toolbar select[name=per_page]")).to_have_value("100")
            expect(page.locator("#registry-results thead th[aria-sort]")).to_have_attribute("aria-sort", "ascending")
            expect(page.locator(".registry-table")).to_contain_text("Alpha")
            expect(page.locator(".registry-table")).not_to_contain_text("Renamed")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            self.assertNotIn("q=", page.url)
            with page.expect_request(lambda request: kept(request, q="lab", per_page="50")):
                page.locator(".list-toolbar select[name=per_page]").select_option("50")
            expect(page.locator(".registry-table")).to_contain_text("Alpha")
            self.assertNotIn("per_page=", page.url)
            browser.close()
        posted = [(method, url.split("?")[0]) for method, url in posts]
        self.assertIn(("POST", f"{self.live_server_url}{edit_path}"), posted)
        self.assertIn(("POST", f"{self.live_server_url}{delete_path}"), posted)
        self.assertFalse(any(url.rstrip("/").endswith(list_path.rstrip("/")) for method, url in posted))
        with self.assertRaises(services.Gateway.DoesNotExist):
            gateway.refresh_from_db()

    def test_slide_over_keeps_the_page_and_falls_back_when_it_is_gone(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        target = None
        for number in range(26):
            target = services.create_gateway(
                world.olive, location_id=world.loc_north.pk, identifier=f"batch-{number:02d}",
                hostname=f"batch{number:02d}.lab", name=f"Batch {number:02d}",
            )
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="other-gw",
            hostname="other.example", name="Other",
        )
        edit_path = reverse("observe_gateway_edit", args=[target.pk])
        delete_path = reverse("observe_gateway_delete", args=[target.pk])
        list_path = reverse("admin_gateways_view")
        posts = []

        def kept(request, **expected):
            return (
                request.method == "GET"
                and request.headers.get("hx-request") == "true"
                and all(_query_has(request.url, key, value) for key, value in expected.items())
            )

        def controls_ready(page):
            page.wait_for_function(
                """() => {
                  const node = document.querySelector("#registry-results [hx-get]");
                  const data = node && node["htmx-internal-data"];
                  return !!(data && data.initHash);
                }"""
            )

        with sync_playwright() as playwright:
            browser, page = self._open_gateways(playwright, world.olive.email, list_path, posts)
            search = page.locator("#registry-search")
            with page.expect_response(lambda response: kept(response.request, q="Batch")):
                search.fill("Batch")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            controls_ready(page)
            with page.expect_response(lambda response: kept(response.request, q="Batch", page="2")):
                page.locator("#registry-results").get_by_role("link", name="Next").click()
            expect(page.locator("#registry-results tbody tr")).to_have_count(1)
            expect(page.locator("#registry-results tbody tr")).to_contain_text("Batch 25")
            controls_ready(page)

            page.get_by_role("link", name="View Batch 25").click()
            detail = page.get_by_role("dialog", name="Gateways details")
            content = detail.locator(".shell-detail-content")
            expect(detail).to_be_visible()
            content.get_by_role("link", name="Edit gateway").click()
            expect(content.get_by_role("button", name="Save gateway")).to_be_visible()
            self.assertTrue(content.locator("form").evaluate("form => form.action").endswith(edit_path))
            content.locator('select[name="zone"]').select_option("Warehouse")
            on_page = dict(q="Batch", sort="name", dir="asc", per_page="25", page="2")
            with page.expect_response(lambda response: kept(response.request, **on_page)):
                content.get_by_role("button", name="Save gateway").click()
            expect(search).to_have_value("Batch")
            expect(page.locator("#registry-results tbody tr")).to_have_count(1)
            expect(page.locator("#registry-results tbody tr")).to_contain_text("Batch 25")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            self.assertNotIn("q=", page.url)

            content.get_by_role("link", name="Delete gateway").click()
            expect(content.get_by_role("button", name="Delete gateway")).to_be_visible()
            self.assertTrue(content.locator("form").evaluate("form => form.action").endswith(delete_path))
            with page.expect_response(lambda response: kept(response.request, **on_page)):
                content.get_by_role("button", name="Delete gateway").click()
            expect(detail).not_to_be_visible()
            expect(search).to_have_value("Batch")
            expect(page.locator(".registry-table")).to_contain_text("Batch 00")
            expect(page.locator(".registry-table")).not_to_contain_text("Batch 25")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            expect(page.locator("#registry-results")).to_contain_text("1–25 of 25")
            self.assertNotIn("page=", page.url)
            browser.close()
        posted = [(method, url.split("?")[0]) for method, url in posts]
        self.assertIn(("POST", f"{self.live_server_url}{edit_path}"), posted)
        self.assertIn(("POST", f"{self.live_server_url}{delete_path}"), posted)
        self.assertFalse(any(url.rstrip("/").endswith(list_path.rstrip("/")) for method, url in posted))

    def test_a_committed_delete_posts_once_when_the_list_refresh_fails(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        gateway = services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="slide-gw",
            hostname="slide.lab", name="Slide", zone="Warehouse",
        )
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="other-gw",
            hostname="other.example", name="Other", zone="Warehouse",
        )
        delete_path = reverse("observe_gateway_delete", args=[gateway.pk])
        list_path = reverse("admin_gateways_view")
        posts = []

        def fail_fragment(route):
            if route.request.headers.get("hx-request") == "true":
                route.abort("failed")
            else:
                route.continue_()

        with sync_playwright() as playwright:
            browser, page = self._open_gateways(playwright, world.olive.email, list_path, posts)
            search = page.locator("#registry-search")
            with page.expect_response(lambda response: (
                response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
                and _query_has(response.request.url, "q", "Slide")
            )):
                search.fill("Slide")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            page.get_by_role("link", name="View Slide").click()
            detail = page.get_by_role("dialog", name="Gateways details")
            content = detail.locator(".shell-detail-content")
            content.get_by_role("link", name="Delete gateway").click()
            expect(content.get_by_role("button", name="Delete gateway")).to_be_visible()
            page.route(f"**{list_path}**", fail_fragment)
            content.get_by_role("button", name="Delete gateway").click()
            expect(content.get_by_role("button", name="Refresh list")).to_be_visible()
            expect(page.locator(".registry-table")).to_contain_text("Slide")
            posted = [(method, url.split("?")[0]) for method, url in posts]
            self.assertEqual(posted, [("POST", f"{self.live_server_url}{delete_path}")])
            page.unroute(f"**{list_path}**", fail_fragment)
            with page.expect_response(lambda response: (
                response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
                and _query_has(response.request.url, "q", "Slide")
            )):
                content.get_by_role("button", name="Refresh list").click()
            expect(detail).not_to_be_visible()
            expect(search).to_have_value("Slide")
            expect(page.locator(".registry-table")).not_to_contain_text("Slide")
            expect(page.locator(".registry-table")).not_to_contain_text("Other")
            self.assertEqual(
                [(method, url.split("?")[0]) for method, url in posts],
                [("POST", f"{self.live_server_url}{delete_path}")],
            )
            browser.close()
        with self.assertRaises(services.Gateway.DoesNotExist):
            gateway.refresh_from_db()

    def test_a_rejected_edit_does_not_refresh_and_stays_usable(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="alpha",
            hostname="taken.lab", name="Alpha", zone="Warehouse",
        )
        gateway = services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="keep-gw",
            hostname="keep.lab", name="Keep", zone="Shipping",
        )
        edit_path = reverse("observe_gateway_edit", args=[gateway.pk])
        list_path = reverse("admin_gateways_view")
        posts = []
        fragments = []

        with sync_playwright() as playwright:
            browser, page = self._open_gateways(playwright, world.olive.email, list_path, posts)
            page.on(
                "request",
                lambda request: fragments.append(request.url) if request.headers.get("hx-request") == "true" else None,
            )
            page.get_by_role("link", name="View Keep").click()
            detail = page.get_by_role("dialog", name="Gateways details")
            content = detail.locator(".shell-detail-content")
            content.get_by_role("link", name="Edit gateway").click()
            expect(content.get_by_role("button", name="Save gateway")).to_be_visible()
            fragments.clear()
            posts.clear()
            content.locator('input[name="hostname"]').fill("taken.lab")
            content.get_by_role("button", name="Save gateway").click()
            expect(content.get_by_role("alert")).to_contain_text("duplicate")
            # The refresh used to start in the same turn as the error. Give that request time to show up.
            page.wait_for_timeout(400)
            self.assertEqual(fragments, [])
            expect(content.get_by_role("button", name="Save gateway")).to_be_enabled()
            expect(content.locator('input[name="hostname"]')).to_be_enabled()
            expect(content.locator('input[name="hostname"]')).to_have_value("taken.lab")
            self.assertTrue(content.locator("form").evaluate("form => form.action").endswith(edit_path))
            self.assertEqual(
                [(method, url.split("?")[0]) for method, url in posts],
                [("POST", f"{self.live_server_url}{edit_path}")],
            )
            content.locator('input[name="hostname"]').fill("free.lab")
            content.locator('input[name="name"]').fill("Renamed")
            with page.expect_response(lambda response: (
                response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
            )):
                content.get_by_role("button", name="Save gateway").click()
            expect(content).to_contain_text("Renamed")
            expect(page.locator("#registry-results")).to_contain_text("Renamed")
            self.assertEqual(
                [(method, url.split("?")[0]) for method, url in posts],
                [
                    ("POST", f"{self.live_server_url}{edit_path}"),
                    ("POST", f"{self.live_server_url}{edit_path}"),
                ],
            )
            browser.close()
        gateway.refresh_from_db()
        self.assertEqual((gateway.name, gateway.hostname), ("Renamed", "free.lab"))

    def test_a_lost_edit_response_is_reread_without_a_second_post(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        gateway = services.create_gateway(
            world.olive, location_id=world.loc_north.pk, identifier="slide-gw",
            hostname="slide.lab", name="Slide", zone="Warehouse",
        )
        edit_path = reverse("observe_gateway_edit", args=[gateway.pk])
        list_path = reverse("admin_gateways_view")
        posts = []

        def abort_post(route):
            if route.request.method == "POST":
                route.abort("failed")
            else:
                route.continue_()

        with sync_playwright() as playwright:
            browser, page = self._open_gateways(playwright, world.olive.email, list_path, posts)
            page.get_by_role("link", name="View Slide").click()
            detail = page.get_by_role("dialog", name="Gateways details")
            content = detail.locator(".shell-detail-content")
            content.get_by_role("link", name="Edit gateway").click()
            expect(content.get_by_role("button", name="Save gateway")).to_be_visible()
            page.route(f"**{edit_path}**", abort_post)
            content.locator('input[name="name"]').fill("Renamed")
            with page.expect_response(lambda response: (
                response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
                and list_path in response.request.url
            )):
                content.get_by_role("button", name="Save gateway").click()
            expect(content.get_by_role("alert")).to_contain_text("not confirmed")
            expect(detail).to_be_visible()
            expect(content.get_by_role("button", name="Save gateway")).to_be_enabled()
            expect(page.locator(".registry-table")).to_contain_text("Slide")
            expect(page.locator(".registry-table")).not_to_contain_text("Renamed")
            self.assertEqual(
                [(method, url.split("?")[0]) for method, url in posts],
                [("POST", f"{self.live_server_url}{edit_path}")],
            )
            page.unroute(f"**{edit_path}**", abort_post)
            with page.expect_response(lambda response: (
                response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
            )):
                content.get_by_role("button", name="Save gateway").click()
            expect(content).to_contain_text("Renamed")
            expect(page.locator("#registry-results")).to_contain_text("Renamed")
            self.assertEqual(
                [(method, url.split("?")[0]) for method, url in posts],
                [
                    ("POST", f"{self.live_server_url}{edit_path}"),
                    ("POST", f"{self.live_server_url}{edit_path}"),
                ],
            )
            browser.close()
        gateway.refresh_from_db()
        self.assertEqual(gateway.name, "Renamed")
