"""The admin logs (owner ruling on #48): status changes, notifications, sign-offs; read-only; a rolling 48-hour view; 12-month retention;
a business-process audit trail as much as a troubleshooting aid."""
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO

from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import Client, TestCase
from django.utils import timezone

from apps.access import services as access
from apps.locations import services as locations
from apps.logs import services
from apps.logs.models import LogEntry
from apps.notifications import services as notifications
from apps.notifications.models import NotificationEvent as E
from config import testkit
from config.testkit import member


def signed_in(email):
    client = Client()
    assert client.post("/login/", {"email": email, "password": testkit.PASSWORD}).status_code == 302
    return client


class LogBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        w = cls.w = testkit.World()
        cls.admin = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        cls.mgr = member(w.olive, w.acme, "mia@acme.example", (w.north, "agora.site_manager"))
        cls.user = member(w.olive, w.acme, "uma@acme.example", (w.north, "agora.site_user"))
        co = locations.create_company(w.olive, w.acme, "Eagle Foods")
        cls.dock = locations.create_client_site(w.olive, co, name="Eagle Dock", **testkit.ADDRESS)
        cls.cuser = member(w.olive, w.acme, "cy@eagle.example", (cls.dock.node, "agora.client_site_user"))

    def log(self, kind, summary, node=None, hours_ago=1, **kw):
        return services.record(self.w.acme, kind, summary, node=node, at=timezone.now() - timedelta(hours=hours_ago), **kw)


class WindowTests(LogBase):
    def test_the_view_is_a_rolling_48_hour_window(self):
        w = self.w
        self.log(LogEntry.STATUS_CHANGE, "recent", w.north, hours_ago=47)
        self.log(LogEntry.STATUS_CHANGE, "old", w.north, hours_ago=49)
        self.assertEqual([e.summary for e in services.recent(self.admin, w.acme)], ["recent"])
        later = timezone.now() + timedelta(hours=3)  # the window rolls with the clock
        self.assertEqual(services.recent(self.admin, w.acme, now=later), [])

    def test_an_entry_says_what_happened_to_what_and_who_did_it(self):
        w = self.w
        services.record(w.acme, LogEntry.SIGNOFF, "Signed off: release to ship", node=w.north, subject="Order SO-1042", actor=self.mgr, detail={"from": "packed", "to": "released"})
        (entry,) = services.recent(self.admin, w.acme)
        self.assertEqual((entry.kind, entry.subject, entry.actor_email, entry.detail["to"]), ("signoff", "Order SO-1042", "mia@acme.example", "released"))

    def test_only_the_known_kinds_and_the_tenants_own_nodes(self):
        w = self.w
        with self.assertRaises(ValueError):
            services.record(w.acme, "gossip", "x")
        _, _, other_root = w.second_tenant()
        with self.assertRaises(ValueError):
            services.record(w.acme, LogEntry.SYSTEM, "x", node=other_root)

    def test_raising_and_clearing_a_notification_leaves_a_log_line(self):
        w = self.w
        event = notifications.record_event(w.acme, w.north, E.LOW_INVENTORY, "Low inventory: resin")
        notifications.clear_event(event)
        summaries = [e.summary for e in services.recent(self.admin, w.acme)]
        self.assertEqual(sorted(summaries), ["Cleared: Low inventory: Low inventory: resin", "Low inventory: Low inventory: resin"])
        self.assertTrue(all(e.kind == "notification" for e in services.recent(self.admin, w.acme)))


class ReadAccessTests(LogBase):
    def setUp(self):
        w = self.w
        self.log(LogEntry.STATUS_CHANGE, "north line", w.north)
        self.log(LogEntry.STATUS_CHANGE, "south line", w.south)
        self.log(LogEntry.SYSTEM, "tenant-wide line")

    def test_an_administrator_and_the_owner_read_everything(self):
        for actor in (self.admin, self.w.olive):
            self.assertEqual({e.summary for e in services.recent(actor, self.w.acme)}, {"north line", "south line", "tenant-wide line"})

    def test_a_site_manager_reads_their_sites_lines_only(self):
        self.assertEqual({e.summary for e in services.recent(self.mgr, self.w.acme)}, {"north line"})

    def test_site_users_and_clients_read_no_logs(self):
        for actor in (self.user, self.cuser):
            with self.assertRaises(access.PolicyDenied):
                services.recent(actor, self.w.acme)
            self.assertFalse(services.can_view(actor, self.w.acme))

    def test_the_console_view_follows_and_is_read_only(self):
        self.assertIn("north line", signed_in("mia@acme.example").get("/monitor/logs/application-logs/").content.decode())
        body = signed_in("adam@acme.example").get("/monitor/logs/application-logs/").content.decode()
        for text in ("north line", "south line", "tenant-wide line", "last 48 hours", "12 months"):
            self.assertIn(text, body)
        self.assertNotIn("south line", signed_in("mia@acme.example").get("/monitor/logs/application-logs/").content.decode())
        for email in ("uma@acme.example", "cy@eagle.example"):
            self.assertEqual(signed_in(email).get("/monitor/logs/application-logs/").status_code, 404, email)
        admin = signed_in("adam@acme.example")
        for method in ("post", "put", "patch", "delete"):
            self.assertEqual(getattr(admin, method)("/monitor/logs/application-logs/").status_code, 405, method)
        self.assertNotIn("<form", body.split("<table")[1])  # nothing to edit or delete in the table

    def test_the_nav_offers_logs_only_to_those_who_can_open_them(self):
        self.assertIn('title="Application logs"', signed_in("adam@acme.example").get("/").content.decode())
        self.assertNotIn('title="Application logs"', signed_in("uma@acme.example").get("/").content.decode())

    def test_only_one_route_serves_logs_and_it_is_a_read(self):
        from django.urls import resolve

        self.assertEqual(resolve("/monitor/logs/application-logs/").view_name, "console:logs")
        legacy = signed_in("adam@acme.example").get("/logs/")
        self.assertEqual((legacy.status_code, legacy["Location"]), (301, "/monitor/logs/application-logs/"))
