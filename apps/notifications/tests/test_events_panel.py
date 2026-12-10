"""The events panel: Agora's business events (never device telemetry), shown to signed-in viewers by reach, in Canopy's panel mechanics."""
import re
from datetime import timedelta
from pathlib import Path

from django.test import Client, TestCase
from django.utils import timezone

from apps.locations import services as locations
from apps.notifications import services
from apps.notifications.models import NotificationEvent as E
from config import testkit
from config.testkit import member

PW = testkit.PASSWORD
PANEL = "/events/panel/"
STATIC = Path(__file__).resolve().parents[2] / "core" / "static" / "core"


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
        for kind in types or [k for k, _ in E.TYPES]:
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
        self.assertIn("not subscribed to any site yet", body)
        self.assertNotIn("Order SO-1042", body)
        self.subscribe(self.corp, self.south, E.LOW_INVENTORY)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        self.assertIn("Low inventory: resin 40", body)
        self.assertNotIn("Order SO-1042 shipped", body)  # a type is its own opt-in too

    def test_the_card_carries_type_title_subtitle_description_detail_lines_and_utc_times(self):
        self.subscribe(self.corp, self.north)
        self.subscribe(self.corp, self.south)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        for text in ("Order shipped", "Order SO-1042 shipped", "Eagle Bridges", "2 pallets", "Carrier: ACME Freight", "Below the reorder point."):
            self.assertIn(text, body)
        self.assertRegex(body, r'Raised <time datetime="\d{4}-\d\d-\d\dT[\d:]+Z" data-local>')

    def test_issue_type_events_get_a_status_pill_and_one_off_events_do_not(self):
        self.subscribe(self.corp, self.north)
        self.subscribe(self.corp, self.south)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        shipped = body[body.index("Order SO-1042 shipped"):]
        self.assertNotIn("badge", shipped[:shipped.index("</article>")])
        low = body[body.index("Low inventory: resin 40"):]
        self.assertIn(">Open</span>", low[:low.index("</article>")])
        services.clear_event(self.at_south)
        body = signed_in("corp@acme.example").get(PANEL).content.decode()
        self.assertIn(">Cleared</span>", body)
        self.assertRegex(body, r"· Cleared <time")

    def test_card_text_is_escaped(self):
        self.subscribe(self.ann, self.north)
        services.record_event(self.w.acme, self.north, E.ORDER_UPDATED, "<script>alert(1)</script>")
        body = signed_in("ann@acme.example").get(PANEL).content.decode()
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;script&gt;", body)

    def test_empty_state(self):
        self.subscribe(self.ann, self.north)
        E.objects.all().delete()
        self.assertIn("No recent events yet.", signed_in("ann@acme.example").get(PANEL).content.decode())

    def test_not_permitted_state_for_no_grant_and_for_a_client_app_role_alone(self):
        for email in ("wes@acme.example", "mo@acme.example"):
            body = signed_in(email).get(PANEL).content.decode()
            self.assertIn("Events are not available for your role.", body, email)
            self.assertNotIn("Order SO-1042", body, email)

    def test_a_client_user_sees_only_their_own_sites_events(self):
        services.record_event(self.w.acme, self.dock, E.ORDER_SHIPPED, "Order SO-2001 shipped to Eagle")
        self.subscribe(self.cli, self.dock)
        body = signed_in("cli@eagle.example").get(PANEL).content.decode()
        self.assertIn("Order SO-2001 shipped to Eagle", body)
        self.assertNotIn("Order SO-1042", body)


class PanelAccessTests(PanelBase):
    def test_signed_out_gets_a_bare_401_not_a_login_page(self):
        response = Client().get(PANEL)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.content, b"")

    def test_read_only_and_never_cached(self):
        client = signed_in("ann@acme.example")
        self.assertEqual(client.post(PANEL).status_code, 405)
        self.assertIn("no-store", client.get(PANEL)["Cache-Control"])


class RecordEventTests(PanelBase):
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


class ChromeTests(PanelBase):
    def page(self, client):
        return client.get("/").content.decode()

    def test_the_right_bar_is_on_signed_in_pages_with_canopys_structure(self):
        body = self.page(signed_in("olive@acme.example"))
        self.assertIn('<aside id="rightbar" class="rightbar"', body)
        self.assertIn("hx-preserve", body[body.index('<aside id="rightbar"'):body.index("</aside>", body.index('<aside id="rightbar"'))])
        self.assertIn('id="rb-toggle"', body)
        self.assertLess(body.index('id="rb-toggle"'), body.index('id="rb-events-panel"'))  # chevron at the top-left, before the content
        panel = body[body.index('id="rb-events-panel"'):]
        panel = panel[:panel.index(">")]
        self.assertIn('hx-get="/events/panel/"', panel)
        for trigger in ("load", "revealed", "rightbar:expand from:body"):
            self.assertIn(trigger, panel)
        self.assertIn('hx-target="#rb-events-panel"', panel)
        self.assertLess(body.index('id="rightbar"'), body.index("</body>"))
        self.assertRegex(body, r'(?s)<main id="main"[^>]*>.*</main>\s*<aside id="rightbar"')  # content column, then the panel

    def test_no_right_bar_before_sign_in(self):
        for path in ("/login/", "/no-such-page/"):
            body = Client().get(path).content.decode()
            self.assertNotIn("rightbar", body.replace("right-panel.js", ""), path)
            self.assertNotIn("rb-events-panel", body, path)

    def test_the_panel_is_present_on_other_signed_in_pages_too(self):
        client = signed_in("olive@acme.example")
        for path in ("/people/", "/sites/", "/no-such-page/"):
            self.assertIn('id="rightbar"', client.get(path).content.decode(), path)


class StateScriptAndStyleTests(TestCase):
    """The panel's collapse mechanics are CSS and a small script; assert the pieces that make them work (the rendered run is in the PR)."""

    def test_script_remembers_the_choice_with_a_separate_tablet_key_and_applies_it_before_paint(self):
        js = (STATIC / "right-panel.js").read_text()
        self.assertIn("layout.rightbar.collapsed", js)
        self.assertIn('".tablet"', js)
        self.assertIn("(max-width: 1180px), (hover: none) and (max-width: 1366px)", js)  # Canopy's tablet query
        self.assertIn("rightbar:expand", js)

    def test_base_loads_the_script_synchronously_in_head_before_the_stylesheet(self):
        body = Client().get("/no-such-page/").content.decode()
        head = body[:body.index("</head>")]
        tag = re.search(r'<script src="[^"]*right-panel\.js"></script>', head)
        self.assertIsNotNone(tag)  # no defer: it runs before first paint
        self.assertLess(tag.start(), head.index("core/base.css"))

    def test_widths_are_canopys_and_the_collapse_reflows_the_content_column(self):
        css = (STATIC / "base.css").read_text()
        self.assertIn("--rb-w:270px", css)  # Canopy's 18rem at its 15px root
        self.assertIn('html[data-rightbar="collapsed"] .layout { --rb-w:48.75px; }', css)  # its 3.25rem
        self.assertIn("var(--rb-w)", css)
