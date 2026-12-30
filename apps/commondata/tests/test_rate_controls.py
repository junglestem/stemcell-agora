"""Per-integration request budget, host shaping, and failure backoff."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase

from apps.commondata.capture_health import list_capture_health
from apps.commondata.collector.budget import RequestBudget, outbound, using_budget
from apps.commondata.collector.errors import BudgetExhausted, PollError
from apps.commondata.collector.http import Http, Response
from apps.commondata.collector.pollers import proxmox, render, square, websites
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.stage import Outcome, Record
from apps.commondata.partner_integrations import change_partner, partner_catalog
from apps.core.services import utcnow
from apps.notifications.models import NotificationEvent
from config.testkit import World


class HostShapingTests(SimpleTestCase):
    def _gate(self, resolver):
        clock = {"t": 0.0}
        lock = threading.Lock()

        def now():
            with lock:
                return clock["t"]

        def sleep(seconds):
            with lock:
                clock["t"] += seconds

        gate = RequestBudget(clock=now, sleep=sleep, resolver=resolver, host_interval=1)
        return gate, clock, lock

    def test_one_resolved_host_is_serialized_and_a_retry_waits(self):
        def resolver(host):
            if host == "broken.example":
                raise OSError("dns")
            return {"a.example": ["192.0.2.10"], "b.example": ["192.0.2.10"], "c.example": ["192.0.2.20"]}[host]

        gate, clock, lock = self._gate(resolver)
        spans = []

        def claim(integration, url):
            token = gate.bind(integration, 10)
            try:
                with outbound(url):
                    with lock:
                        start = clock["t"]
                    # The body holds the lane. Sleeping under the test lock would
                    # deadlock the other claim, which records its start with that lock.
                    gate.sleep(2)
                    with lock:
                        spans.append((start, clock["t"]))
            finally:
                gate.unbind(token)

        threads = [
            threading.Thread(target=claim, args=("proxmox", "https://a.example/nodes")),
            threading.Thread(target=claim, args=("github", "https://b.example/repos")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(spans), 2)
        first, second = sorted(spans)
        self.assertGreaterEqual(second[0], first[1])
        self.assertGreaterEqual(second[0] - first[0], 2)

        token = gate.bind("proxmox", 10)
        try:
            with outbound("https://a.example/retry"):
                with lock:
                    retried = clock["t"]
        finally:
            gate.unbind(token)
        self.assertGreaterEqual(retried - second[0], 1)

        with outbound("https://a.example/unscoped"):
            pass

    def test_different_hosts_do_not_wait_on_each_other(self):
        gate, clock, lock = self._gate(lambda host: ["192.0.2.10"] if host == "a.example" else ["192.0.2.20"])
        entered = threading.Barrier(2)
        starts = []

        def claim(url):
            token = gate.bind("websites", 10)
            try:
                with outbound(url):
                    entered.wait(timeout=2)
                    with lock:
                        starts.append(clock["t"])
            finally:
                gate.unbind(token)

        threads = [
            threading.Thread(target=claim, args=("https://a.example/",)),
            threading.Thread(target=claim, args=("https://c.example/",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(starts, [0.0, 0.0])

    def test_an_unresolved_name_is_still_serialized(self):
        def resolver(host):
            raise OSError("dns")

        gate, clock, lock = self._gate(resolver)
        token = gate.bind("websites", 10)
        try:
            with outbound("https://broken.example/a"):
                with lock:
                    first = clock["t"]
            with outbound("https://broken.example/b"):
                with lock:
                    second = clock["t"]
            with outbound("https://other.example/"):
                with lock:
                    other = clock["t"]
        finally:
            gate.unbind(token)
        self.assertGreaterEqual(second - first, 1)
        self.assertEqual(other, second)

    def test_a_spent_budget_does_not_hold_the_destination(self):
        gate, _clock, _lock = self._gate(lambda host: ["192.0.2.10"])
        held = threading.Event()
        release = threading.Event()

        def hold():
            token = gate.bind("github", 5)
            try:
                with outbound("https://a.example/"):
                    held.set()
                    release.wait(2)
            finally:
                gate.unbind(token)

        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(held.wait(2))
        done = threading.Event()
        seen = []

        def exhausted():
            token = gate.bind("proxmox", 1)
            try:
                gate.spend("proxmox", 1)
                try:
                    with outbound("https://a.example/"):
                        seen.append("entered")
                except BudgetExhausted:
                    seen.append("raised")
            finally:
                gate.unbind(token)
                done.set()

        threading.Thread(target=exhausted).start()
        self.assertTrue(done.wait(0.5), seen)
        release.set()
        holder.join(2)
        self.assertEqual(seen, ["raised"])

    def test_the_website_probe_holds_the_host_through_the_response(self):
        """A second probe of the same host waits until the first response is closed.

        Timing the start of ``outbound`` misses this. The live probe used to
        release the lane after ``connect`` and read the response with the lane free.
        """
        gate = RequestBudget(
            clock=time.monotonic, sleep=time.sleep, resolver=lambda host: ["192.0.2.10"], host_interval=0,
        )
        entered = threading.Event()
        release = threading.Event()
        attempts = []
        errors = []
        lock = threading.Lock()

        class Connection:
            def __init__(self, host, port, timeout=None, context=None):
                with lock:
                    attempts.append(host)
                self.sock = self._Socket()
                self.closed = False

            class _Socket:
                def getpeercert(self, binary_form=False):
                    return b"certificate DER" if binary_form else {"notAfter": "Dec 31 23:59:59 2027 GMT"}

                def settimeout(self, timeout):
                    return None

            def connect(self):
                return None

            def request(self, method, path, headers=None):
                return None

            def getresponse(self):
                entered.set()
                if not release.wait(3):
                    raise TimeoutError("response stayed open")

                class Response:
                    status = 200

                    def read(self):
                        return b"<html></html>"

                    def getheaders(self):
                        return []

                    def getheader(self, name):
                        return None

                return Response()

            def close(self):
                self.closed = True

        def probe():
            token = gate.bind("websites", 10)
            try:
                websites.RealProber().observe("junglestem.com", "https://junglestem.com/")
            except Exception as exc:
                errors.append(exc)
            finally:
                gate.unbind(token)

        with patch.object(websites.http.client, "HTTPSConnection", Connection):
            first = threading.Thread(target=probe)
            second = threading.Thread(target=probe)
            first.start()
            self.assertTrue(entered.wait(2))
            second.start()
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline and second.is_alive():
                with lock:
                    if len(attempts) > 1:
                        break
                time.sleep(0.01)
            with lock:
                self.assertEqual(attempts, ["junglestem.com"])
            release.set()
            first.join(3)
            second.join(3)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        with lock:
            self.assertEqual(attempts, ["junglestem.com", "junglestem.com"])


class BudgetStopTests(TestCase):
    def setUp(self):
        self.world = World()
        call_command("seed_collector_config", "--org-node-id", str(self.world.north.pk), verbosity=0)
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, request_budget = 3, settings = %s::jsonb
                WHERE integration_key = 'square'
            """, ['{"SQUARE_ENVIRONMENT": "sandbox"}'])
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'square'")

    def test_a_poll_stops_at_the_budget_and_the_next_cycle_resumes(self):
        """Square's next cycle continues the payment window the cap did not reach.

        A budget of three is locations, customers, and the newest payment window.
        The following cycle asks for the next window. It does not read locations again.
        """
        clock = {"t": 0.0}

        def sleep(seconds):
            clock["t"] += seconds

        gate = RequestBudget(
            clock=lambda: clock["t"], sleep=sleep, resolver=lambda host: ["192.0.2.10"], host_interval=0,
        )
        calls = []
        windows = square._windows(self.now)

        def transport(method, url, **kwargs):
            calls.append((url, kwargs.get("params"), kwargs.get("json")))
            if url.endswith("/v2/locations"):
                body = {"locations": [{"id": "LOC1", "status": "ACTIVE"}]}
            elif url.endswith("/v2/customers/search"):
                body = {"customers": [{"id": "cust-1"}], "count": 1}
            elif url.endswith("/v2/payments"):
                body = {"payments": [{"id": f"pay-{len(calls)}", "location_id": "LOC1"}]}
            else:
                body = {}
            return Response(200, json.dumps(body).encode())

        with using_budget(gate):
            cycle(
                connection, now=self.now, environ={"SQUARE_ACCESS_TOKEN": "square-token"},
                registry={"square": square}, transport=transport, completed=lambda: self.now,
            )
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT due_at, consecutive_failures, last_error_class, cadence_anchor, backoff_until, cursor
                    FROM collector_state WHERE integration_key = 'square'
                """)
                due, failures, error, anchor, backoff, stored = cursor.fetchone()
                cursor.execute("""
                    SELECT outcome, error_class FROM collector_run WHERE integration_key = 'square'
                """)
                run = cursor.fetchone()
            if isinstance(stored, str):
                stored = json.loads(stored)
            self.assertEqual([url.rsplit("/", 1)[-1] for url, _params, _body in calls], [
                "locations", "search", "payments",
            ])
            self.assertEqual(calls[2][1]["end_time"], windows[0][1])
            self.assertEqual(stored["phase"], square.PAYMENTS_DATASET)
            self.assertEqual(stored["window"], 1)
            self.assertEqual(stored["locations"], ["LOC1"])
            self.assertEqual(failures, 0)
            self.assertIsNone(error)
            self.assertIsNone(anchor)
            self.assertIsNone(backoff)
            self.assertEqual(due, self.now + timedelta(seconds=300))
            self.assertEqual(run, ("settled", None))

            clock["t"] += 60
            cycle(
                connection, now=due, environ={"SQUARE_ACCESS_TOKEN": "square-token"},
                registry={"square": square}, transport=transport, completed=lambda: due,
            )
        self.assertEqual(calls[3][0].rsplit("/", 1)[-1], "payments")
        self.assertEqual(calls[3][1]["end_time"], windows[1][1])
        self.assertNotEqual(calls[3][1]["end_time"], windows[0][1])
        self.assertTrue(all(not url.endswith("/v2/locations") for url, _params, _body in calls[3:]))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT consecutive_failures, last_error_class, cursor
                FROM collector_state WHERE integration_key = 'square'
            """)
            failures, error, stored = cursor.fetchone()
        if isinstance(stored, str):
            stored = json.loads(stored)
        self.assertEqual((failures, error), (0, None))
        self.assertEqual(stored["phase"], square.PAYMENTS_DATASET)
        self.assertEqual(stored["window"], 4)

    def test_websites_keeps_the_sites_read_before_the_budget(self):
        gate = RequestBudget(host_interval=0, resolver=lambda host: ["192.0.2.10"])
        up = {"state": "up", "latency_ms": 1, "detail": "ok"}
        seen = []

        class Prober:
            def dns(self, host):
                return dict(up)

            def observe(self, host, url):
                with outbound(f"https://{host}/"):
                    seen.append(host)
                    return dict(up), dict(up), dict(up)

        sites = [
            {"slug": "one-example", "name": "One", "host": "one.example", "url": "https://one.example/"},
            {"slug": "two-example", "name": "Two", "host": "two.example", "url": "https://two.example/"},
        ]
        token = gate.bind("websites", 1)
        try:
            outcome = websites.poll(
                {}, {"sites": sites}, now=datetime(2026, 12, 16, tzinfo=timezone.utc), timeout=5,
                state_cursor=None, http=Http(transport=lambda *args, **kwargs: Response(200, b"")),
                sleep=lambda _seconds: None, prober=Prober(),
            )
        finally:
            gate.unbind(token)
        self.assertEqual(seen, ["one.example"])
        self.assertTrue(outcome.budget_limited)
        self.assertFalse(outcome.failed)
        self.assertEqual({record.source_record for record in outcome.records}, {"one-example"})
        self.assertEqual(outcome.prune_datasets, frozenset())


class FailureBackoffTests(TestCase):
    def setUp(self):
        self.world = World()
        call_command("seed_collector_config", "--org-node-id", str(self.world.north.pk), verbosity=0)
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'proxmox'")
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'proxmox'")

    def _state(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT due_at, consecutive_failures, last_error_class, backoff_until
                FROM collector_state WHERE integration_key = 'proxmox'
            """)
            return cursor.fetchone()

    def _run(self, poll, moment, *, completed=None):
        cycle(
            connection, now=moment, environ={}, registry={"proxmox": SimpleNamespace(poll=poll)},
            completed=completed or (lambda: moment),
        )

    def test_backoff_doubles_until_a_day_and_a_success_restores_the_cadence(self):
        def fail(credentials, settings, **kwargs):
            raise PollError("HTTP_401")

        moment = self.now
        waits = []
        for _ in range(4):
            self._run(fail, moment)
            due, failures, error, backoff = self._state()
            waits.append(int((due - moment).total_seconds()))
            self.assertEqual(error, "HTTP_401")
            self.assertEqual(backoff, due)
            self.assertFalse(cycle(
                connection, now=due - timedelta(seconds=6), environ={},
                registry={"proxmox": SimpleNamespace(poll=fail)},
            ))
            self.assertEqual(self._state()[1], failures)
            moment = due
        self.assertEqual(waits, [300, 600, 1200, 2400])

        def succeed(credentials, settings, **kwargs):
            return Outcome([
                Record(dataset, "pve", {"name": "pve", "starttime": int(moment.timestamp())}, observed_at=moment + timedelta(microseconds=1))
                for dataset in proxmox.DATASETS
            ])

        self._run(succeed, moment)
        due, failures, error, backoff = self._state()
        self.assertEqual(failures, 0)
        self.assertIsNone(error)
        self.assertIsNone(backoff)
        self.assertEqual(due, moment + timedelta(seconds=300))

    def test_retry_after_is_the_floor_and_is_not_snapped_earlier(self):
        hints = iter((600, 601, 300))

        def fail(credentials, settings, **kwargs):
            raise PollError("HTTP_429", retry_after=int(next(hints)))

        moment = self.now
        waits = []
        for _ in range(3):
            self._run(fail, moment)
            due, _failures, _error, backoff = self._state()
            waits.append(int((due - moment).total_seconds()))
            self.assertEqual(backoff, due)
            moment = due
        self.assertEqual(waits, [600, 601, 1200])

    def test_backoff_off_ignores_retry_after_and_does_not_double(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET failure_backoff = false WHERE integration_key = 'proxmox'")

        def fail(credentials, settings, **kwargs):
            raise PollError("HTTP_429", retry_after=900)

        moment = self.now
        for expected in (1, 2):
            self._run(fail, moment)
            due, failures, _error, backoff = self._state()
            self.assertEqual(failures, expected)
            self.assertIsNone(backoff)
            self.assertEqual(due, moment + timedelta(seconds=300))
            moment = due

    def test_a_manual_pin_and_a_manual_poll_clear_the_wait(self):
        def fail(credentials, settings, **kwargs):
            raise PollError("HTTP_429", retry_after=900)

        self._run(fail, self.now)
        stretched, failures, _error, backoff = self._state()
        self.assertEqual((failures, backoff), (1, stretched))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET department_tenant_id = %s, department_code = 'operations'
                WHERE integration_key = 'proxmox'
            """, [self.world.acme.pk])
        change_partner(
            actor=self.world.olive, node=self.world.north, key="proxmox", action="save",
            data={"department": "operations", "cadence_seconds": "60"},
        )
        due, failures, _error, backoff = self._state()
        self.assertEqual(failures, 1)
        self.assertIsNone(backoff)
        self.assertNotEqual(due, stretched)
        self.assertLess(abs((due - utcnow()).total_seconds()), 120)

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_state
                SET due_at = %s, backoff_until = %s, consecutive_failures = 5, last_fire_mark = NULL
                WHERE integration_key = 'proxmox'
            """, (self.now, self.now + timedelta(hours=5)))
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 60, failure_backoff = true
                WHERE integration_key = 'proxmox'
            """)
        self._run(fail, self.now)
        due, failures, _error, backoff = self._state()
        self.assertEqual(failures, 6)
        self.assertEqual(due, self.now + timedelta(seconds=1920))
        self.assertEqual(backoff, due)
        self.assertFalse(cycle(
            connection, now=due - timedelta(seconds=6), environ={},
            registry={"proxmox": SimpleNamespace(poll=fail)},
        ))
        self.assertEqual(self._state()[1], 6)

    def test_re_enabling_or_the_toggle_clears_backoff_without_resetting_failures(self):
        def fail(credentials, settings, **kwargs):
            raise PollError("HTTP_401")

        self._run(fail, self.now)
        self._run(fail, self.now + timedelta(seconds=300))
        stretched, failures, _error, backoff = self._state()
        self.assertEqual(failures, 2)
        self.assertEqual(backoff, stretched)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET department_tenant_id = %s, department_code = 'operations'
                WHERE integration_key = 'proxmox'
            """, [self.world.acme.pk])
        change_partner(
            actor=self.world.olive, node=self.world.north, key="proxmox", action="set_failure_backoff",
            data={"failure_backoff": "false"},
        )
        due, failures, _error, backoff = self._state()
        self.assertEqual(failures, 2)
        self.assertIsNone(backoff)
        self.assertNotEqual(due, stretched)
        self.assertLess(abs((due - utcnow()).total_seconds()), 400)

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET failure_backoff = true WHERE integration_key = 'proxmox'
            """)
            cursor.execute("""
                UPDATE collector_state SET backoff_until = %s, due_at = %s WHERE integration_key = 'proxmox'
            """, (self.now + timedelta(hours=5), self.now + timedelta(hours=5)))
        change_partner(
            actor=self.world.olive, node=self.world.north, key="proxmox", action="disable", data={},
        )
        change_partner(
            actor=self.world.olive, node=self.world.north, key="proxmox", action="save",
            data={"department": "operations", "cadence_seconds": ""},
        )
        due, failures, _error, backoff = self._state()
        self.assertEqual(failures, 2)
        self.assertIsNone(backoff)
        self.assertNotEqual(due, self.now + timedelta(hours=5))


class BackoffHealthTests(TestCase):
    def setUp(self):
        self.world = World()
        call_command("seed_collector_config", "--org-node-id", str(self.world.north.pk), verbosity=0)
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'render'")
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'render'")

    def test_a_backed_off_integration_shows_the_next_attempt_and_gains_no_failures(self):
        """A first real failure keeps the policy deadline, including when it equals the cadence.

        One fresh dataset and one never staged would be Partial. Health must not
        pull that row forward while the failure backoff is still waiting.
        """
        moment = utcnow().replace(microsecond=0)
        calls = []
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 300, failure_backoff = true
                WHERE integration_key = 'render'
            """)

        def fail(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome(
                [Record(render.SERVICE_DATASET, "srv-1", {"id": "srv-1", "updatedAt": moment.isoformat()}, observed_at=moment)],
                failed=True, error_class="HTTP_401",
            )

        cycle(
            connection, now=moment, environ={}, registry={"render": SimpleNamespace(poll=fail)},
            completed=lambda: moment,
        )
        waiting_until = moment + timedelta(seconds=300)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT due_at, consecutive_failures, backoff_until, partial_retries
                FROM collector_state WHERE integration_key = 'render'
            """)
            due, failures, backoff, retries = cursor.fetchone()
        self.assertEqual(calls, [moment])
        self.assertEqual(failures, 1)
        self.assertEqual(due, waiting_until)
        self.assertEqual(backoff, waiting_until)
        self.assertEqual(retries, 0)
        row = next(item for item in list_capture_health() if item["key"] == "render")
        self.assertEqual(row["badges"][0]["value"], "Backing off")
        self.assertTrue(row["backing_off"])
        self.assertEqual(row["backoff_until"], waiting_until)
        self.assertEqual(row["failures_n"], 1)
        health = render_to_string("console/_health_badges.html", {"row": row})
        self.assertIn("Backing off until", health)
        self.assertIn('id="capture-backoff-render"', health)
        catalog, _departments = partner_catalog(actor=self.world.olive, node=self.world.north, selected="render")
        partner = next(item for item in catalog if item["key"] == "render")
        detail = render_to_string("console/_partner_badges.html", {"row": partner})
        self.assertIn("Backing off until", detail)
        self.assertIn('id="partner-backoff"', detail)
        self.assertEqual(partner["api"]["value"], "Backing off")

        cycle(
            connection, now=moment + timedelta(seconds=60), environ={},
            registry={"render": SimpleNamespace(poll=fail)}, completed=lambda: moment,
        )
        self.assertEqual(calls, [moment])
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT due_at, consecutive_failures, partial_retries
                FROM collector_state WHERE integration_key = 'render'
            """)
            self.assertEqual(cursor.fetchone(), (waiting_until, 1, 0))
        self.assertFalse(NotificationEvent.objects.filter(
            event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle="render", cleared_at__isnull=True,
        ).exists())
