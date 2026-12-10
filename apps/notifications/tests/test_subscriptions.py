"""Opt-in per-site subscriptions (owner addenda 2 and 3 on #48; the profile bell was retired in #82)."""
from django.test import Client, TestCase

from apps.access import services as access
from apps.locations import services as locations
from apps.notifications import services
from apps.notifications.models import NotificationEvent as E
from apps.notifications.models import NotificationOptIn as Opt
from config import testkit
from config.testkit import member

PANEL = "/events/panel/"
PROFILE = "/account/notifications/"


def signed_in(email):
    client = Client()
    assert client.post("/login/", {"email": email, "password": testkit.PASSWORD}).status_code == 302
    return client


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        w = cls.w = testkit.World()
        cls.company = locations.create_company(w.olive, w.acme, "Eagle Foods")
        cls.dock = locations.create_client_site(w.olive, cls.company, name="Eagle Dock", **testkit.ADDRESS).node
        cls.yard = locations.create_client_site(w.olive, cls.company, name="Eagle Yard", **testkit.ADDRESS).node
        cls.ann = member(w.olive, w.acme, "ann@acme.example", (w.north, "agora.site_user"))
        cls.cy = member(w.olive, w.acme, "cy@eagle.example", (cls.dock, "agora.client_site_user"))
        cls.wes = member(w.olive, w.acme, "wes@acme.example")

    def shipped(self, node, title="Order shipped"):
        return services.record_event(self.w.acme, node, E.ORDER_SHIPPED, title)


class OptInTests(Base):
    def test_nobody_is_subscribed_to_anything_until_they_say_so(self):
        self.assertEqual(Opt.objects.count(), 0)
        event = self.shipped(self.w.north)
        self.assertEqual(services.recipients(event), [])
        panel = services.events_for(self.ann, self.w.acme)
        self.assertEqual((panel.permitted, panel.subscribed, panel.events), (True, False, []))

    def test_a_subscription_is_per_site_and_per_type_and_toggles_without_being_removed(self):
        w = self.w
        sub = services.set_subscription(self.ann, w.north, E.ORDER_SHIPPED, enabled=True)
        self.assertEqual(services.recipients(self.shipped(w.north)), [self.ann])
        self.assertEqual(services.recipients(self.shipped(w.south)), [])  # not inherited sideways: South is a different site
        services.set_subscription(self.ann, w.north, E.ORDER_SHIPPED, enabled=False)
        self.assertEqual(services.recipients(self.shipped(w.north)), [])
        self.assertEqual(Opt.objects.filter(pk=sub.pk).count(), 1)  # switched off, still there
        services.set_subscription(self.ann, w.north, E.ORDER_SHIPPED, enabled=True)
        self.assertEqual(Opt.objects.filter(user=self.ann).count(), 1)  # one row per (site, type): a toggle never duplicates
        services.set_subscription(self.ann, w.north, E.LOW_INVENTORY, enabled=True)
        self.assertEqual(services.recipients(services.record_event(w.acme, w.north, E.ORDER_UPDATED, "x")), [])  # another type: no

    def test_a_subscription_never_inherits_from_the_company_or_the_root(self):
        w = self.w
        admin = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        for node in (w.acme_root, self.company):
            with self.assertRaises(services.SubscriptionError):
                services.set_subscription(admin, node, E.ORDER_SHIPPED, enabled=True)
        services.set_subscription(admin, w.north, E.ORDER_SHIPPED, enabled=True)
        self.assertEqual(services.recipients(self.shipped(self.dock)), [])  # a subscription at North says nothing about client sites

    def test_you_subscribe_only_at_sites_within_your_access(self):
        with self.assertRaises(services.SubscriptionError):
            services.set_subscription(self.cy, self.yard, E.ORDER_SHIPPED, enabled=True)  # a client's access is its assigned site
        with self.assertRaises(services.SubscriptionError):
            services.set_subscription(self.wes, self.w.north, E.ORDER_SHIPPED, enabled=True)  # no grant, no access
        services.set_subscription(self.cy, self.dock, E.ORDER_SHIPPED, enabled=True)
        self.assertEqual({n.name for n in services.subscribable_sites(self.cy, self.w.acme)}, {"Eagle Dock"})
        self.assertEqual({n.name for n in services.subscribable_sites(self.ann, self.w.acme)}, {"North", "South", "Eagle Dock", "Eagle Yard"})

    def test_agoras_notifications_are_business_events_device_telemetry_is_canopys(self):
        for kind in ("gateway_offline", "sensor_out_of_range", "telemetry_alert"):
            with self.assertRaises(services.SubscriptionError):
                services.set_subscription(self.ann, self.w.north, kind, enabled=True)
            with self.assertRaises(ValueError):
                services.record_event(self.w.acme, self.w.north, kind, "x")
        self.assertEqual({k for k, _ in E.TYPES}, {"order_updated", "order_shipped", "order_backlogged", "order_complete", "order_confirmed",
                                                      "shipping_commitment_missed", "low_inventory"})

    def test_revoked_access_silences_a_subscription_without_touching_it(self):
        services.set_subscription(self.cy, self.dock, E.ORDER_SHIPPED, enabled=True)
        event = self.shipped(self.dock)
        self.assertEqual(services.recipients(event), [self.cy])
        access.revoke_role(self.w.olive, self.cy, self.dock, "agora.client_site_user")
        self.assertEqual(services.recipients(event), [])
        self.assertEqual(Opt.objects.filter(user=self.cy, enabled=True).count(), 1)
        self.assertEqual(services.events_for(self.cy, self.w.acme).permitted, False)

    def test_a_deactivated_person_receives_nothing(self):
        from apps.accounts import services as accounts

        services.set_subscription(self.ann, self.w.north, E.ORDER_SHIPPED, enabled=True)
        accounts.set_active(self.ann, False)
        self.assertEqual(services.recipients(self.shipped(self.w.north)), [])


class PanelTests(Base):
    def test_the_panel_has_no_silenced_state_and_shows_exactly_what_was_subscribed(self):
        w = self.w
        self.assertEqual(services.Panel._fields, ("permitted", "subscribed", "events"))
        services.set_subscription(self.ann, w.north, E.ORDER_SHIPPED, enabled=True)
        event = self.shipped(w.north)
        self.shipped(w.south)  # not subscribed
        panel = services.events_for(self.ann, w.acme)
        self.assertEqual((panel.permitted, panel.subscribed, [e.pk for e in panel.events]), (True, True, [event.pk]))

    def test_subscriptions_are_per_person(self):
        services.set_subscription(self.ann, self.w.north, E.ORDER_SHIPPED, enabled=True)
        services.set_subscription(self.cy, self.dock, E.ORDER_SHIPPED, enabled=True)
        self.assertEqual(services.recipients(self.shipped(self.dock)), [self.cy])
        self.assertEqual(services.recipients(self.shipped(self.w.north)), [self.ann])

    def test_the_bell_is_gone_from_the_service_layer_and_the_schema(self):
        self.assertFalse(hasattr(services, "set_bell") or hasattr(services, "bell_paused"))
        from django.apps import apps

        with self.assertRaises(LookupError):
            apps.get_model("notifications", "NotificationProfile")


class ProfilePageTests(Base):
    def test_the_profile_page_sets_the_subscription_matrix_for_the_signed_in_person_only(self):
        w = self.w
        c = signed_in("ann@acme.example")
        body = c.get(PROFILE).content.decode()
        for text in ("North", "South", "Order shipped", "Low inventory", "Eagle Dock"):
            self.assertIn(text, body)
        for gone in ("Bell", "bell", "Silence all", "Turn notifications back on"):
            self.assertNotIn(gone, body)  # the control is gone from the page
        self.assertNotIn(">Acme<", body.split("<table")[1])  # sites only: the tenant company is not a row
        c.post(PROFILE, {"action": "subscriptions", "sub": [f"{w.north.pk}:order_shipped", f"{self.dock.pk}:low_inventory"]})
        self.assertEqual(set(Opt.objects.filter(user=self.ann, enabled=True).values_list("node__name", "event_type")), {("North", "order_shipped"), ("Eagle Dock", "low_inventory")})
        c.post(PROFILE, {"action": "subscriptions", "sub": [f"{w.north.pk}:order_shipped"]})  # unticking switches off, it does not delete
        self.assertEqual(Opt.objects.filter(user=self.ann).count(), 2)
        self.assertEqual(Opt.objects.filter(user=self.ann, enabled=True).count(), 1)
        before = sorted(Opt.objects.filter(user=self.ann).values_list("node_id", "event_type", "enabled"))
        self.assertEqual(c.post(PROFILE, {"action": "bell", "bell": "off"}).status_code, 302)  # retired action: an unknown action, like any other
        self.assertEqual(sorted(Opt.objects.filter(user=self.ann).values_list("node_id", "event_type", "enabled")), before)  # no state changed
        self.assertEqual(Opt.objects.filter(user=self.ann, enabled=True).count(), 1)
        self.assertEqual(c.get(PANEL).content.decode().count("silenced"), 0)
        self.assertEqual(len(services.events_for(self.ann, w.acme).events), 0)  # nothing raised yet; and it is not "silenced", just empty
        self.assertEqual(Opt.objects.filter(user__in=[self.cy, self.wes]).count(), 0)  # nobody else's set moved

    def test_a_client_sees_only_their_own_site_on_the_page_and_cannot_post_another(self):
        c = signed_in("cy@eagle.example")
        body = c.get(PROFILE).content.decode()
        self.assertIn("Eagle Dock", body)
        for absent in ("North", "South", "Eagle Yard"):
            self.assertNotIn(f">{absent}<", body)
        c.post(PROFILE, {"action": "subscriptions", "sub": [f"{self.yard.pk}:order_shipped", f"{self.w.north.pk}:order_shipped"]})
        self.assertEqual(Opt.objects.filter(user=self.cy).count(), 0)  # a site outside their access is simply not a choice

    def test_signed_out_is_sent_to_sign_in_and_the_profile_menu_links_here(self):
        self.assertEqual(Client().get(PROFILE).status_code, 302)
        self.assertIn(PROFILE, signed_in("ann@acme.example").get("/").content.decode())
