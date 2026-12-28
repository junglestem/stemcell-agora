"""The events panel: Agora's business events (never device telemetry), shown to signed-in viewers by reach, in Canopy's panel mechanics."""
import re
from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import Client, TestCase
from django.utils import timezone

from apps.locations import services as locations
from apps.notifications import services
from apps.notifications.models import NotificationEvent as E
from config import testkit
from config.testkit import member

PW = testkit.PASSWORD
PANEL = "/health/business-events/"


def signed_in(email):
    client = Client()
    assert client.post("/login/", {"email": email, "password": PW}).status_code == 302
    return client


class PanelBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        self.north, self.south = w.north, w.south
        self.company = locations.create_company(w.olive, w.acme, "Eagle Foods")
        self.client_loc = locations.create_client_site(w.olive, self.company, name="Eagle Dock", **testkit.ADDRESS)
        self.dock = self.client_loc.node
        self.ann = member(w.olive, w.acme, "ann@acme.example", (self.north, "agora.site_user"))  # tenant account: reads everywhere
        self.corp = member(w.olive, w.acme, "corp@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.cli = member(w.olive, w.acme, "cli@eagle.example", (self.dock, "agora.client_site_user"))  # client: its own site only
        self.moab = member(w.olive, w.acme, "mo@acme.example", (self.north, "moab.operator"))  # a client-app role: not Agora business data
        self.wes = member(w.olive, w.acme, "wes@acme.example")  # a member with no grant
        self.at_north = services.record_event(w.acme, self.north, E.ORDER_SHIPPED, "Order SO-1042 shipped", subtitle="Eagle Bridges", detail_lines=["2 pallets", "Carrier: ACME Freight"])
        self.at_south = services.record_event(w.acme, self.south, E.LOW_INVENTORY, "Low inventory: resin 40", description="Below the reorder point.")

    def subscribe(self, user, node, *types, enabled=True):
        for kind in types or [k for k, _ in E.SUBSCRIPTION_TYPES]:
            services.set_subscription(user, node, kind, enabled=enabled)


class PanelContentTests(PanelBase):
    def test_a_viewer_sees_the_events_of_the_sites_and_types_they_subscribed_to_newest_first(self):
        self.subscribe(self.ann, self.north)
        later = services.record_event(self.w.acme, self.north, E.ORDER_UPDATED, "Order SO-1042 updated", raised_at=timezone.now() + timedelta(minutes=5))
        body = signed_in("ann@acme.example").get(PANEL).content.decode()
        self.assertIn("Order SO-1042 shipped", body)
        self.assertNotIn("Low inventory", body)  # South is readable by Ann (tenant account) but she did not opt in there
        self.assertLess(body.index(later.title), body.index("Order SO-1042 shipped"))

    def test_nothing_is_on_until_the_person_opts_in(self):
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        self.assertIn("No site subscriptions", body)
        self.assertNotIn("Order SO-1042", body)
        self.subscribe(self.corp, self.south, E.LOW_INVENTORY)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        self.assertIn("Low inventory: resin 40", body)
        self.assertNotIn("Order SO-1042 shipped", body)  # a type is its own opt-in too

    def test_the_table_carries_type_title_subtitle_description_detail_lines_and_utc_times(self):
        self.subscribe(self.corp, self.north)
        self.subscribe(self.corp, self.south)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        for text in ("Order shipped", "Order SO-1042 shipped", "Eagle Bridges", "2 pallets", "Carrier: ACME Freight", "Below the reorder point."):
            self.assertIn(text, body)
        self.assertRegex(body, r'<time datetime="\d{4}-\d\d-\d\dT[\d:]+Z" data-local>')
        self.assertIn("Raised", body)

    def test_issue_type_events_get_a_status_pill_and_one_off_events_do_not(self):
        self.subscribe(self.corp, self.north)
        self.subscribe(self.corp, self.south)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        shipped = body[body.index("Order SO-1042 shipped"):]
        self.assertNotIn("badge", shipped[:shipped.index("</tr>")])
        low = body[body.index("Low inventory: resin 40"):]
        self.assertIn(">Open</span>", low[:low.index("</tr>")])
        services.clear_event(self.at_south)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        low = body[body.index("Low inventory: resin 40"):body.index("</tr>", body.index("Low inventory: resin 40"))]
        self.assertIn(">Cleared</span>", low)
        self.assertEqual(len(re.findall(r"<time ", low)), 2)

    def test_card_text_is_escaped(self):
        self.subscribe(self.ann, self.north)
        services.record_event(self.w.acme, self.north, E.ORDER_UPDATED, "<script>alert(1)</script>")
        body = signed_in("ann@acme.example").get(PANEL).content.decode()
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;script&gt;", body)

    def test_empty_state(self):
        self.subscribe(self.ann, self.north)
        E.objects.all().delete()
        self.assertIn("No recent events", signed_in("ann@acme.example").get(PANEL).content.decode())

    def test_not_permitted_state_for_no_grant_and_for_a_client_app_role_alone(self):
        for email in ("wes@acme.example", "mo@acme.example"):
            body = signed_in(email).get(PANEL).content.decode()
            self.assertIn("Events unavailable", body, email)
            self.assertNotIn("Order SO-1042", body, email)

    def test_the_stat_strip_and_table_card_are_the_panel_and_today_narrows_the_window(self):
        self.subscribe(self.ann, self.north)
        old = services.record_event(
            self.w.acme, self.north, E.ORDER_UPDATED, "Order SO-1 updated last week",
            raised_at=timezone.now() - timedelta(days=10),
        )
        client = signed_in("ann@acme.example")
        body = client.get(PANEL).content.decode()
        self.assertIn('class="stat-table"', body)
        self.assertIn('class="stat-strip"', body)
        self.assertIn('class="list-card stat-table-card"', body)
        self.assertIn("Order SO-1 updated last week", body)
        self.assertNotIn("event-card", body)
        self.assertIn(">Today<", body)
        narrowed = client.get(PANEL, {"range": "today"}).content.decode()
        self.assertNotIn(old.title, narrowed)
        self.assertIn("Order SO-1042 shipped", narrowed)
        self.assertRegex(narrowed, r'stat-col-label[\s\S]*?Events[\s\S]*?stat-col-value">1<')

    def test_targets_and_routing_use_the_same_stat_table(self):
        client = signed_in("olive@acme.example")
        targets = client.get("/health/notifications/targets/")
        self.assertEqual(targets.status_code, 200)
        body = targets.content.decode()
        self.assertIn('class="stat-table"', body)
        self.assertIn("0 Targets", body)
        self.assertIn("No targets yet", body)
        self.assertNotIn("event-card", body)
        routing = client.get("/health/notifications/routing/")
        self.assertEqual(routing.status_code, 200)
        route_body = routing.content.decode()
        self.assertIn('class="stat-table"', route_body)
        self.assertIn("0 Routes", route_body)
        self.assertIn("No routes", route_body)

    def test_integration_health_shows_for_a_reader_without_an_opt_in_and_clears_in_place(self):
        services.record_event(
            self.w.acme, self.north, E.INTEGRATION_HEALTH, "Render is Partial",
            subtitle="render", detail_lines=["deploy (never staged)"],
        )
        services.record_event(
            self.w.acme, self.dock, E.INTEGRATION_HEALTH, "Square is Broken",
            subtitle="square", detail_lines=["HTTP_401"],
        )
        body = signed_in("ann@acme.example").get(PANEL).content.decode()
        self.assertIn("Integration health events are shown for every site you can read.", body)
        self.assertIn("Integration health", body)
        self.assertIn("Render is Partial", body)
        self.assertIn("deploy (never staged)", body)
        self.assertIn("Square is Broken", body)
        self.assertIn(">Open</span>", body)
        self.assertNotIn("Order SO-1042", body)
        hidden = signed_in("wes@acme.example").get(PANEL).content.decode()
        self.assertIn("Events unavailable", hidden)
        self.assertNotIn("Render is Partial", hidden)
        client = signed_in("cli@eagle.example").get(PANEL).content.decode()
        self.assertIn("Square is Broken", client)
        self.assertNotIn("Render is Partial", client)
        self.assertNotIn("Order SO-1042", client)
        event = E.objects.get(subtitle="render")
        services.clear_event(event)
        cleared = signed_in("ann@acme.example").get(PANEL).content.decode()
        row = cleared[cleared.index("Render is Partial"):cleared.index("</tr>", cleared.index("Render is Partial"))]
        self.assertIn(">Cleared</span>", row)
        self.assertIn("Render is Partial", row)

    def test_a_client_user_sees_only_their_own_sites_events(self):
        services.record_event(self.w.acme, self.dock, E.ORDER_SHIPPED, "Order SO-2001 shipped to Eagle")
        self.subscribe(self.cli, self.dock)
        body = signed_in("cli@eagle.example").get(PANEL).content.decode()
        self.assertIn("Order SO-2001 shipped to Eagle", body)
        self.assertNotIn("Order SO-1042", body)


class PanelAccessTests(PanelBase):
    def test_signed_out_uses_the_single_login(self):
        response = Client().get(PANEL)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"].split("?")[0], "/login/")

    def test_read_only_and_never_cached(self):
        client = signed_in("ann@acme.example")
        self.assertEqual(client.post(PANEL).status_code, 405)
        self.assertIn("no-store", client.get(PANEL)["Cache-Control"])


class RecordEventTests(PanelBase):
    def test_integration_health_updates_and_clears_on_the_explicit_connection(self):
        at = timezone.now()
        args = (self.w.acme.pk, self.north.pk, "render", "Render")
        alias = self.at_north._state.db
        event = services.sync_integration_status(
            *args, "Partial", ["deploy (never staged)"], at=at, using=alias,
        )
        # Render's collector has an inert default connection. An implicit write
        # would go through the router and land on that connection.
        with patch("django.db.router.db_for_write", side_effect=ImproperlyConfigured):
            updated = services.sync_integration_status(
                *args, "Partial", ["deploy (stale)"], at=at + timedelta(seconds=300), using=alias,
            )
            self.assertEqual(updated.pk, event.pk)
            self.assertEqual(updated.raised_at, at)
            self.assertEqual(updated.detail_lines, ["deploy (stale)"])
            cleared_at = at + timedelta(seconds=600)
            services.sync_integration_status(*args, "Connected", [], at=cleared_at, using=alias)
        event.refresh_from_db()
        self.assertEqual(event.cleared_at, cleared_at)

    def test_unknown_type_and_foreign_node_are_refused(self):
        with self.assertRaises(ValueError):
            services.record_event(self.w.acme, self.north, "gateway_offline", "x")  # device telemetry is Canopy's domain
        _, _, other_root = self.w.second_tenant()
        with self.assertRaises(ValueError):
            services.record_event(self.w.acme, other_root, E.ORDER_UPDATED, "x")

    def test_a_one_off_event_cannot_be_cleared_and_clearing_twice_keeps_the_first_time(self):
        with self.assertRaises(ValueError):
            services.clear_event(self.at_north)
        first = services.clear_event(self.at_south).cleared_at
        self.assertEqual(services.clear_event(self.at_south).cleared_at, first)
