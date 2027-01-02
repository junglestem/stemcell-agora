import base64
import json
import logging
import ssl
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import Mock, patch
from urllib.parse import unquote

import requests

from django.test import SimpleTestCase

from apps.commondata.collector.budget import RequestBudget
from apps.commondata.collector.emitted import emitted_datasets
from apps.commondata.collector.errors import BudgetExhausted, NotConfigured, PollError
from apps.commondata.collector.http import Http, Response, rate_limit_snapshot, status_error, throttle_wait
from apps.commondata.collector.project import guard, guard_text
from apps.commondata.collector.scope import scope_allows
from apps.commondata.collector.pollers import (
    analytics, github, godaddy, grafana, homeassistant, plaid, porkbun, proxmox, quickbooks, render, square, unifi_home, websites,
)
from apps.commondata.collector.website_sites import SiteError
from apps.commondata.collector.redact import redact
from apps.commondata.collector.pollers.qbo_auth import _refresh

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
SITE = "11111111-1111-1111-1111-111111111111"
DEVICE = "22222222-2222-2222-2222-222222222222"


class Transport:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        status, body, extra = self.handler(method, url, kwargs)
        extra = extra or {}
        if not isinstance(body, (bytes, str)):
            body = json.dumps(body)
        return Response(status, body, extra.get("headers"), extra.get("cookies"))


def run(poll, credentials, settings, handler, cursor=None, prober=None, target_scope=None):
    transport = Transport(handler)
    kwargs = dict(
        now=NOW, timeout=(5, 30), state_cursor=cursor,
        http=Http(transport=transport, timeout=(5, 30)), sleep=lambda seconds: None, prober=prober,
    )
    if target_scope is not None:
        kwargs["target_scope"] = target_scope
    outcome = poll(credentials, settings, **kwargs)
    return outcome, transport.calls


def urls(calls):
    return [url for _, url, _ in calls]


class RedactTests(SimpleTestCase):
    def test_secret_keys_keep_presence_and_other_fields_stay(self):
        payload = redact({"token": "sekrit", "account_number": "1234", "txt": "token-looking", "password": ""})
        self.assertEqual(payload["token"], {"present": True})
        self.assertEqual(payload["account_number"], "1234")
        self.assertEqual(payload["txt"], "token-looking")
        self.assertIsNone(payload["password"])
        self.assertNotIn("sekrit", json.dumps(payload))


class ThrottleTests(SimpleTestCase):
    def test_retry_after_and_the_window_reset_both_count(self):
        self.assertEqual(throttle_wait({"Retry-After": "90", "RateLimit-Reset": "30"}), 90)
        self.assertEqual(throttle_wait({"ratelimit-reset": "1399"}), 1399)
        self.assertIsNone(throttle_wait({"Retry-After": "soon"}))
        self.assertEqual(status_error(Response(429, b"")).retry_after, 0)
        missed = status_error(Response(500, b""))
        self.assertEqual(missed.error_class, "HTTP_500")
        self.assertIsNone(missed.retry_after)

    def test_rate_limit_headers_keep_the_window_counts(self):
        self.assertEqual(rate_limit_snapshot({
            "RateLimit-Limit": "600, 600;w=1380",
            "RateLimit-Remaining": "0",
            "RateLimit-Reset": "1399",
        }), {"limit": 600, "remaining": 0, "reset_seconds": 1399})
        self.assertIsNone(rate_limit_snapshot({"Retry-After": "30"}))
        error = status_error(Response(429, b"", {"RateLimit-Reset": "1399", "RateLimit-Remaining": "0"}))
        self.assertEqual(error.retry_after, 1399)
        self.assertEqual(error.rate_limit["remaining"], 0)

    def test_the_client_spreads_calls_across_the_interval(self):
        clock = {"t": 0.0}
        pauses = []

        def sleep(seconds):
            pauses.append(seconds)
            clock["t"] += seconds

        http = Http(
            transport=lambda method, url, **kwargs: Response(200, b"{}"),
            min_interval=2, sleep=sleep, clock=lambda: clock["t"],
        )
        for _ in range(3):
            http.request("GET", "https://example.test/a")
        self.assertEqual(pauses, [2, 2])


class TransportSecurityTests(SimpleTestCase):
    def test_http_and_unverified_tls_never_reach_the_transport(self):
        def transport(method, url, **kwargs):
            raise AssertionError("transport was called")

        http = Http(transport=transport)
        for url, verify in (
            ("http://pve.example.test/api", True),
            ("https://pve.example.test/api", False),
            ("https://pve.example.test/api", "/no/such/ca.pem"),
        ):
            with self.assertRaises(PollError) as caught:
                http.request("GET", url, verify=verify)
            self.assertEqual(caught.exception.error_class, "insecure_target")


class GuardTests(SimpleTestCase):
    def test_nested_and_non_secret_names_lose_the_credential_value(self):
        token = "collector-token-value-aaa"
        password = "collector-password-bbb"
        payload = guard({
            "label": password,
            "nested": {"note": token},
            "headers": [
                {"name": "Authorization", "value": token},
                {"name": "Accept", "value": "application/json"},
            ],
            "endpoint": f"https://user:{token}@pve.example.test/api",
            "keep": "visible",
        }, [token, password])
        dumped = json.dumps(payload)
        self.assertNotIn(token, dumped)
        self.assertNotIn(password, dumped)
        self.assertEqual(payload["headers"][0]["value"], {"present": True})
        self.assertEqual(payload["headers"][1]["value"], "application/json")
        self.assertEqual(payload["endpoint"], "https://pve.example.test/api")
        self.assertEqual(payload["keep"], "visible")

    def test_a_short_secret_is_removed_from_a_key_a_value_and_an_identifier(self):
        secret = "s3cr3t"
        payload = guard({secret: "marker", "note": f"prefix-{secret}-suffix", "word": "keyboard"}, [secret, "key"])
        self.assertEqual(payload["redacted"], "marker")
        self.assertEqual(payload["note"], "prefix--suffix")
        self.assertEqual(payload["word"], "board")
        self.assertNotIn(secret, json.dumps(payload))
        self.assertIsNone(guard_text(secret, [secret]))
        self.assertEqual(guard_text(f"id-{secret}", [secret]), "id-")

    def test_a_numeric_form_of_a_secret_is_removed_and_other_numbers_stay(self):
        secret = "123456"
        payload = guard({
            "sample": 123456, "label": secret, "ports": 7, "ratio": 1.5,
            "ok": True, "nested": {"n": 123456.0},
        }, [secret])
        self.assertEqual(payload["sample"], "")
        self.assertEqual(payload["label"], "")
        self.assertEqual(payload["ports"], 7)
        self.assertEqual(payload["ratio"], 1.5)
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["nested"]["n"], "")
        self.assertNotIn(secret, json.dumps(payload))
        self.assertEqual(guard({"n": 1, "ok": True}, ["1"]), {"n": "", "ok": True})

    def test_a_decimal_is_compared_before_it_is_formatted(self):
        leading = guard({
            "amount": Decimal("123456.0"),
            "also": 123456.0,
            "fee": Decimal("123456.50"),
            "ordinary": Decimal("19.95"),
            "nested": {"n": Decimal("123456.0")},
            "ports": 7,
            "ok": True,
        }, ["0123456"])
        self.assertEqual(leading["amount"], "")
        self.assertEqual(leading["also"], "")
        self.assertEqual(leading["fee"], "123456.50")
        self.assertEqual(leading["ordinary"], "19.95")
        self.assertEqual(leading["nested"]["n"], "")
        self.assertEqual(leading["ports"], 7)
        self.assertIs(leading["ok"], True)
        self.assertNotIn("0123456", json.dumps(leading))
        self.assertNotIn("123456.0", json.dumps(leading))
        plain = guard({
            "amount": Decimal("123456.0"),
            "fee": Decimal("123456.50"),
            "ordinary": Decimal("19.95"),
            "cursor": {"sample": Decimal("123456.0"), "page": Decimal("3.5")},
        }, ["123456"])
        self.assertEqual(plain["amount"], "")
        self.assertEqual(plain["fee"], "123456.50")
        self.assertEqual(plain["ordinary"], "19.95")
        self.assertEqual(plain["cursor"], {"sample": "", "page": "3.5"})


class ScopeTests(SimpleTestCase):
    def test_an_untagged_source_identity_is_rejected_when_the_binding_is_empty(self):
        self.assertFalse(scope_allows({}, None, payload={"location_id": "LOC1"}))
        self.assertFalse(scope_allows({}, None, payload={"ownerId": "tea-owner"}))

    def test_a_declaration_that_disagrees_with_the_source_is_rejected(self):
        self.assertFalse(scope_allows(
            {"site": "LOC1"}, {"site": "LOC1"}, payload={"id": "pay-1", "location_id": "LOC2"},
        ))
        self.assertFalse(scope_allows({}, {"account": "tea-a"}, payload={"ownerId": "tea-b"}))

    def test_a_matching_declaration_inside_the_binding_is_kept(self):
        self.assertTrue(scope_allows(
            {"site": ["LOC1"]}, {"site": "LOC1"}, payload={"location_id": "LOC1"},
        ))

    def test_a_record_with_no_identity_is_kept_only_while_the_binding_is_empty(self):
        self.assertTrue(scope_allows({}, None, payload={"name": "pve"}))
        self.assertFalse(scope_allows({"site": "home"}, None, payload={"name": "pve"}))


class ProxmoxTests(SimpleTestCase):
    def test_stages_cluster_entries_and_templates_and_only_gets_allowlisted_paths(self):
        def handler(method, url, kwargs):
            self.assertEqual(method, "GET")
            if url.endswith("/cluster/status"):
                return 200, {"data": [{"type": "cluster", "name": "home"}, {"type": "node", "name": "pve", "online": 1}]}, None
            if url.endswith("/qemu"):
                return 200, {"data": [{"vmid": 100, "name": "template", "template": 1}]}, None
            if url.endswith("/tasks"):
                params = kwargs["params"]
                self.assertEqual(params, {"source": "all", "start": params["start"], "limit": 100})
                if params["start"] == 0:
                    return 200, {"data": [{"upid": f"task-{i}", "type": "vzdump"} for i in range(100)]}, None
                self.assertEqual(params["start"], 100)
                return 200, {"data": [{"upid": "task-100", "type": "qmstart", "starttime": 100}]}, None
            return 200, {"data": [] if url.endswith(("/lxc", "/storage")) else {"name": "pve"}}, None

        outcome, calls = run(proxmox.poll, {
            "PROXMOX_TOKEN_ID": "id", "PROXMOX_TOKEN_SECRET": "secret",
        }, {"PROXMOX_HOST": "https://pve.example.test:8006"}, handler)
        self.assertFalse(outcome.failed)
        self.assertTrue(any(record.dataset == "cluster_status" and record.payload["type"] == "cluster" for record in outcome.records))
        self.assertTrue(any(record.dataset == "qemu" and record.payload["template"] == 1 for record in outcome.records))
        self.assertTrue(all(method == "GET" and "/api2/json/" in url for method, url, _ in calls))
        tasks = [record for record in outcome.records if record.dataset == "tasks"]
        self.assertEqual(len(tasks), 101)
        self.assertEqual(tasks[-1].source_record, "pve:task-100")
        self.assertEqual(tasks[-1].payload["type"], "qmstart")
        self.assertEqual(tasks[-1].payload["starttime"], 100)
        self.assertNotIn("secret", json.dumps([record.payload for record in outcome.records]))

    def test_http_and_disabled_verification_are_refused_before_a_request(self):
        def handler(method, url, kwargs):
            raise AssertionError("insecure target was dialed")

        for document in (
            {"PROXMOX_HOST": "http://pve.example.test:8006"},
            {"PROXMOX_HOST": "https://pve.example.test:8006", "PROXMOX_VERIFY_TLS": "off"},
        ):
            with self.assertRaises(PollError) as caught:
                run(proxmox.poll, {"PROXMOX_TOKEN_ID": "id", "PROXMOX_TOKEN_SECRET": "secret"}, document, handler)
            self.assertEqual(caught.exception.error_class, "insecure_target")
        with self.assertRaises(PollError) as caught:
            run(proxmox.poll, {"PROXMOX_TOKEN_ID": "id", "PROXMOX_TOKEN_SECRET": "secret"}, {
                "PROXMOX_HOST": "https://pve.example.test:8006", "PROXMOX_CA_FILE": "/no/such/ca.pem",
            }, handler)
        self.assertEqual(caught.exception.error_class, "invalid_settings")

    def test_a_private_ca_file_is_the_verify_path(self):
        with tempfile.NamedTemporaryFile() as bundle:
            def handler(method, url, kwargs):
                self.assertEqual(kwargs["verify"], bundle.name)
                return 200, {"data": [] if url.endswith(("/status", "/lxc", "/storage", "/qemu", "/tasks")) else {"name": "pve"}}, None

            outcome, calls = run(proxmox.poll, {
                "PROXMOX_TOKEN_ID": "id", "PROXMOX_TOKEN_SECRET": "secret",
            }, {"PROXMOX_HOST": "https://pve.example.test:8006", "PROXMOX_CA_FILE": bundle.name}, handler)
        self.assertTrue(calls)
        self.assertFalse(outcome.failed)


class HomeAssistantTests(SimpleTestCase):
    def test_stages_every_entity_and_requests_full_history_in_batches(self):
        states = [{"entity_id": "weather.home", "state": "sunny", "attributes": {"password": "hide-me"}}]
        states += [{"entity_id": f"sensor.room_{index}", "state": "on"} for index in range(60)]
        requested_ids = []

        def handler(method, url, kwargs):
            self.assertEqual(method, "GET")
            if url.endswith("/api/config"):
                return 200, {"version": "2026.10.0"}, None
            if url.endswith("/api/states"):
                return 200, states, None
            if "/history/period/" in url:
                params = kwargs["params"]
                self.assertEqual(params["significant_changes_only"], "0")
                self.assertEqual(params["end_time"], NOW.isoformat())
                self.assertEqual(set(params), {"filter_entity_id", "end_time", "significant_changes_only"})
                batch = params["filter_entity_id"].split(",")
                requested_ids.extend(batch)
                return 200, [[item] for item in states if item["entity_id"] in batch], None
            if "/logbook/" in url:
                self.assertEqual(kwargs["params"], {"end_time": NOW.isoformat()})
                item = {"entity_id": "weather.home", "when": NOW.isoformat(), "state": "sunny"}
                return 200, [item, item], None
            if url.endswith("/api/discovery_info"):
                return 404, {}, None
            if url.endswith("/api/"):
                return 200, {"message": "API running."}, None
            self.assertTrue(url.endswith(("/services", "/events", "/components", "/calendars")))
            return 200, [], None

        outcome, _ = run(homeassistant.poll, {"HOMEASSISTANT_TOKEN": "token"},
                         {"HOMEASSISTANT_URL": "https://ha.example.test"}, handler)
        self.assertEqual(requested_ids, [item["entity_id"] for item in states])
        weather = next(record for record in outcome.records if record.source_record == "weather.home")
        self.assertEqual(redact(weather.payload)["attributes"]["password"], {"present": True})
        self.assertEqual([record.payload for record in outcome.records if record.dataset == "history"], states)
        logbook = [record for record in outcome.records if record.dataset == "logbook"]
        self.assertEqual(len({record.source_record for record in logbook}), 2)
        self.assertNotIn("discovery_info", {record.dataset for record in outcome.records})
        self.assertEqual(outcome.complete_datasets, set(homeassistant.DATASETS) - {"discovery_info"})

    def test_calendar_list_absence_and_calendar_failures(self):
        for list_status, event_status, expected_error in (
            (404, None, None),
            (500, None, "HTTP_500"),
            (200, 404, "HTTP_404"),
            (200, 200, None),
        ):
            with self.subTest(list_status=list_status, event_status=event_status):
                def handler(method, url, kwargs):
                    if url.endswith(("/api/config", "/api/", "/api/discovery_info")):
                        return 200, {}, None
                    if url.endswith("/api/calendars"):
                        return list_status, [{"entity_id": "calendar.work"}], None
                    if url.endswith("/api/calendars/calendar.work"):
                        self.assertIsNotNone(event_status)
                        return event_status, [{"summary": "Meeting"}], None
                    return 200, [], None

                outcome, _ = run(homeassistant.poll, {"HOMEASSISTANT_TOKEN": "token"},
                                 {"HOMEASSISTANT_URL": "https://ha.example.test"}, handler)
                self.assertEqual(outcome.failed, expected_error is not None)
                self.assertEqual(outcome.error_class, expected_error)
                records = {record.dataset: record for record in outcome.records}
                if list_status == 404:
                    self.assertNotIn("calendar", records)
                    self.assertNotIn("calendar_event", records)
                    self.assertNotIn("calendar", outcome.complete_datasets)
                    continue
                calendar = records["calendar"]
                if list_status != 200:
                    self.assertEqual((calendar.source_record, calendar.error_class),
                                     ("calendars", f"HTTP_{list_status}"))
                    self.assertNotIn("calendar", outcome.complete_datasets)
                    self.assertNotIn("calendar_event", records)
                else:
                    self.assertEqual(calendar.payload, {"entity_id": "calendar.work"})
                    event = records["calendar_event"]
                    if event_status == 404:
                        self.assertEqual(event.error_class, "HTTP_404")
                        self.assertNotIn("calendar_event", outcome.complete_datasets)
                    else:
                        self.assertEqual(event.payload, {
                            "calendar_entity_id": "calendar.work", "summary": "Meeting",
                        })
                        self.assertIn("calendar_event", outcome.complete_datasets)

    def test_a_required_endpoint_returning_404_fails_the_poll(self):
        def handler(method, url, kwargs):
            if url.endswith(("/api/config", "/api/")):
                return 200, {}, None
            if url.endswith(("/api/services", "/api/discovery_info")):
                return 404, {}, None
            return 200, [], None

        outcome, _ = run(homeassistant.poll, {"HOMEASSISTANT_TOKEN": "token"},
                         {"HOMEASSISTANT_URL": "https://ha.example.test"}, handler)
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.error_class, "HTTP_404")


class RenderTests(SimpleTestCase):
    def test_stages_the_service_and_its_deploy(self):
        def handler(method, url, kwargs):
            self.assertEqual(method, "GET")
            if url.endswith("/services"):
                self.assertEqual(kwargs["params"]["includePreviews"], "true")
                self.assertEqual(kwargs["params"]["ownerId"], "tea-fixture0001")
                self.assertEqual(kwargs["params"]["limit"], render.PAGE_SIZE)
                return 200, [{"cursor": "c1", "service": {
                    "id": "srv-1", "name": "web", "type": "web_service", "ownerId": "tea-fixture0001",
                }}], None
            self.assertEqual(kwargs["params"], {"limit": render.PAGE_SIZE})
            return 200, [{"deploy": {"id": "dep-1", "status": "live"}}], None

        outcome, _calls = run(render.poll, {"RENDER_API_KEY": "key"}, {"RENDER_OWNER_ID": "tea-fixture0001"}, handler)
        self.assertEqual({record.dataset for record in outcome.records}, {"service", "deploy"})
        self.assertEqual(outcome.records[0].payload["name"], "web")
        self.assertEqual(outcome.records[1].source_record, "srv-1:dep-1")
        self.assertEqual(outcome.complete_datasets, frozenset({"service", "deploy"}))
        self.assertTrue(all(record.scope == {"account": "tea-fixture0001"} for record in outcome.records))

    def test_includes_previews_every_deploy_and_services_past_twenty_pages(self):
        """The old cuts withheld previews, deploys after the first, and page 21 onward."""
        owner = "tea-fixture0001"
        services = [
            {
                "id": f"srv-{index}",
                "name": "preview-web" if index == 20 else f"web-{index}",
                "type": "web_service",
                "ownerId": owner,
                "suspended": "not_suspended",
                "serviceDetails": {"region": "oregon", "url": f"https://srv-{index}.onrender.com"},
            }
            for index in range(21)
        ]
        history = [
            {"id": "dep-new", "status": "live", "createdAt": "2026-12-20T00:00:00Z"},
            {
                "id": "dep-old", "status": "deactivated", "createdAt": "2026-01-01T00:00:00Z",
                "finishedAt": "2026-01-01T00:10:00Z", "commit": {"id": "abc123"},
            },
        ]
        service_calls = {"n": 0}
        deploy_calls = {}

        def handler(method, url, kwargs):
            self.assertEqual(method, "GET")
            if url.endswith("/services"):
                self.assertEqual(kwargs["params"]["includePreviews"], "true")
                self.assertEqual(kwargs["params"]["limit"], 1)
                index = service_calls["n"]
                service_calls["n"] += 1
                if index >= len(services):
                    return 200, [], None
                return 200, [{"cursor": f"c{index}", "service": services[index]}], None
            service_id = url.rsplit("/services/", 1)[1].split("/deploys", 1)[0]
            self.assertEqual(kwargs["params"]["limit"], 1)
            index = deploy_calls.get(service_id, 0)
            deploy_calls[service_id] = index + 1
            if service_id != "srv-0" or index >= len(history):
                return 200, [], None
            if index == 0:
                self.assertNotIn("cursor", kwargs["params"])
            else:
                self.assertEqual(kwargs["params"]["cursor"], f"d{index - 1}")
            return 200, [{"cursor": f"d{index}", "deploy": history[index]}], None

        with patch.object(render, "PAGE_SIZE", 1):
            outcome, calls = run(render.poll, {"RENDER_API_KEY": "key"}, {"RENDER_OWNER_ID": owner}, handler)
        by_source = {record.source_record: record for record in outcome.records}
        self.assertEqual(service_calls["n"], 22)
        self.assertEqual(by_source["srv-20"].payload["name"], "preview-web")
        self.assertEqual(by_source["srv-0:dep-old"].payload["status"], "deactivated")
        self.assertEqual(by_source["srv-0:dep-new"].payload["status"], "live")
        self.assertEqual(len([record for record in outcome.records if record.dataset == "service"]), 21)
        self.assertEqual(outcome.complete_datasets, frozenset({"service", "deploy"}))
        self.assertGreater(sum(url.endswith("/services") for _, url, _ in calls), 20)

    def test_a_full_deploy_page_without_a_cursor_does_not_keep_only_the_first(self):
        def handler(method, url, kwargs):
            if url.endswith("/services"):
                return 200, [{"cursor": "c1", "service": {"id": "srv-1", "ownerId": "tea-fixture0001"}}], None
            return 200, [{"deploy": {"id": "dep-1", "status": "live"}}], None

        with patch.object(render, "PAGE_SIZE", 1):
            with self.assertRaises(PollError) as caught:
                run(render.poll, {"RENDER_API_KEY": "key"}, {"RENDER_OWNER_ID": "tea-fixture0001"}, handler)
        self.assertEqual(caught.exception.error_class, "invalid_response")

    def test_a_service_from_another_owner_is_rejected(self):
        def handler(method, url, kwargs):
            if url.endswith("/services"):
                return 200, [{"cursor": "c1", "service": {"id": "srv-1", "ownerId": "tea-otherowner", "name": "web"}}], None
            raise AssertionError(url)

        with self.assertRaises(PollError) as caught:
            run(render.poll, {"RENDER_API_KEY": "key"}, {"RENDER_OWNER_ID": "tea-fixture0001"}, handler)
        self.assertEqual(caught.exception.error_class, "conflicting_scope")


class SquareTests(SimpleTestCase):
    def test_reads_every_location_in_bounded_windows(self):
        """Orders follow /v2/locations, including a location that has no payment in the pull."""
        customer_pages = {"n": 0}
        windows = square._windows(NOW)

        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": [
                    {"id": "LOC1", "status": "ACTIVE"},
                    {"id": "LOC_QUIET", "status": "INACTIVE"},
                ]}, None
            if url.endswith("/v2/customers/search"):
                customer_pages["n"] += 1
                self.assertEqual(method, "POST")
                self.assertEqual(kwargs["json"]["count"], True)
                self.assertNotIn("query", kwargs["json"])
                if customer_pages["n"] == 1:
                    body = {"customers": [{"id": "cust-1"}], "cursor": "next", "count": 2}
                    return 200, body, None
                self.assertEqual(kwargs["json"]["cursor"], "next")
                return 200, {"customers": [{"id": "cust-2"}], "count": 2}, None
            if url.endswith("/v2/payments") or url.endswith("/v2/payouts"):
                self.assertIn((kwargs["params"]["begin_time"], kwargs["params"]["end_time"]), windows)
                self.assertIn(kwargs["params"]["location_id"], {"LOC1", "LOC_QUIET"})
                if kwargs["params"]["location_id"] != "LOC1" or kwargs["params"]["end_time"] != windows[0][1]:
                    key = "payouts" if url.endswith("/v2/payouts") else "payments"
                    return 200, {key: []}, None
                if url.endswith("/v2/payments"):
                    return 200, {"payments": [{"id": "pay-1", "location_id": "LOC1"}]}, None
                return 200, {"payouts": [{"id": "po-1", "location_id": "LOC1"}]}, None
            if url.endswith("/v2/orders/search"):
                self.assertEqual(kwargs["json"]["location_ids"], ["LOC1", "LOC_QUIET"])
                self.assertEqual(
                    kwargs["json"]["query"]["filter"]["state_filter"]["states"], list(square.ORDER_STATES),
                )
                return 200, {"orders": [
                    {"id": "ord-1", "location_id": "LOC1"},
                    {"id": "ord-quiet", "location_id": "LOC_QUIET"},
                ]}, None
            if url.endswith("/v2/subscriptions/search"):
                self.assertEqual(set(kwargs["json"]) - {"cursor"}, set())
                return 200, {"subscriptions": [{"id": "sub-1", "location_id": "LOC1"}]}, None
            if url.endswith("/v2/bank-accounts"):
                self.assertFalse(kwargs["params"])
                return 200, {"bank_accounts": [{"id": "ba-1"}]}, None
            raise AssertionError(url)

        outcome, calls = run(square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler)
        by_id = {record.source_record: record for record in outcome.records if record.state == "settled"}
        self.assertEqual(by_id["LOC1"].dataset, square.LOCATIONS_DATASET)
        self.assertEqual(by_id["LOC1"].payload, {"id": "LOC1", "status": "ACTIVE"})
        self.assertEqual(by_id["LOC1"].scope, {"site": "LOC1"})
        self.assertEqual(by_id["LOC_QUIET"].payload, {"id": "LOC_QUIET", "status": "INACTIVE"})
        self.assertEqual(by_id["LOC_QUIET"].scope, {"site": "LOC_QUIET"})
        self.assertEqual(by_id["pay-1"].scope, {"site": "LOC1"})
        self.assertEqual(by_id["ord-1"].scope, {"site": "LOC1"})
        self.assertEqual(by_id["ord-quiet"].scope, {"site": "LOC_QUIET"})
        self.assertIsNone(by_id["cust-1"].scope)
        self.assertIsNone(by_id["ba-1"].scope)
        self.assertEqual(customer_pages["n"], 2)
        self.assertFalse(any(record.state == "failed" for record in outcome.records))
        self.assertEqual(sum(url.endswith("/v2/locations") for url in urls(calls)), 1)
        self.assertFalse(any("balance" in url for url in urls(calls)))
        self.assertFalse(any(url.endswith("/v2/customers") and not url.endswith("/search") for url in urls(calls)))
        self.assertFalse(any(record.empty for record in outcome.records))

    def test_order_search_chunks_cover_every_location(self):
        identities = [f"L{index:02d}" for index in range(11)]
        chunks = []

        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": [{"id": identity} for identity in identities]}, None
            if url.endswith("/v2/orders/search"):
                chunks.append(list(kwargs["json"]["location_ids"]))
                self.assertEqual(
                    kwargs["json"]["query"]["filter"]["state_filter"]["states"], list(square.ORDER_STATES),
                )
                return 200, {"orders": []}, None
            if url.endswith("/v2/payments") or url.endswith("/v2/payouts"):
                key = "payouts" if url.endswith("/v2/payouts") else "payments"
                return 200, {key: []}, None
            if "customers/search" in url:
                return 200, {"customers": [], "count": 0}, None
            key = "bank_accounts" if "bank-accounts" in url else "subscriptions"
            return 200, {key: []}, None

        outcome, _calls = run(
            square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler,
        )
        self.assertEqual(chunks, [identities[:10], identities[10:]])
        empty = [record for record in outcome.records if record.empty]
        self.assertEqual(
            [record.dataset for record in empty if record.dataset == square.ORDERS_DATASET],
            [square.ORDERS_DATASET],
        )

    def test_a_customer_page_cap_fails_closed(self):
        issued = {"n": 0}

        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": []}, None
            if url.endswith("/v2/customers/search"):
                issued["n"] += 1
                return 200, {"customers": [{"id": f"cust-{issued['n']}"}], "cursor": f"page-{issued['n']}", "count": 99999}, None
            raise AssertionError(url)

        with self.assertRaises(PollError) as caught:
            run(square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler)
        self.assertEqual(caught.exception.error_class, "too_many")
        self.assertEqual(issued["n"], square.MAX_PAGES)

    def test_a_payment_without_a_location_fails_that_dataset(self):
        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": [{"id": "LOC1"}]}, None
            if url.endswith("/v2/payments"):
                self.assertEqual(kwargs["params"]["location_id"], "LOC1")
                if kwargs["params"]["end_time"] != square._windows(NOW)[0][1]:
                    return 200, {"payments": []}, None
                return 200, {"payments": [{"id": "pay-1"}]}, None
            if url.endswith("/v2/orders/search"):
                return 200, {"orders": []}, None
            if "customers/search" in url:
                return 200, {"customers": [{"id": "cust-1"}], "count": 1}, None
            key = "bank_accounts" if "bank-accounts" in url else "subscriptions"
            return 200, {key: []}, None

        outcome, _calls = run(square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler)
        failed = [record for record in outcome.records if record.state == "failed"]
        self.assertEqual([(record.dataset, record.source_record, record.error_class) for record in failed], [
            (square.PAYMENTS_DATASET, "pay-1", "missing_scope"),
        ])
        self.assertTrue(any(
            record.dataset == square.CUSTOMERS_DATASET and record.state == "settled" for record in outcome.records
        ))
        self.assertFalse(outcome.failed)

    def test_a_refused_dataset_keeps_the_error_and_the_other_datasets(self):
        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": [{"id": "LOC1"}]}, None
            if url.endswith("/v2/customers/search"):
                return 403, {"errors": [{"code": "INSUFFICIENT_SCOPES", "detail": "hidden"}]}, None
            if url.endswith("/v2/payments"):
                if kwargs["params"]["end_time"] != square._windows(NOW)[0][1]:
                    return 200, {"payments": []}, None
                return 200, {"payments": [{"id": "pay-1", "location_id": "LOC1"}]}, None
            if url.endswith("/v2/orders/search"):
                return 200, {"errors": [{"code": "not a code"}]}, None
            key = "bank_accounts" if "bank-accounts" in url else "subscriptions"
            return 200, {key: []}, None

        outcome, _calls = run(square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler)
        failed = {(record.dataset, record.error_class) for record in outcome.records if record.state == "failed"}
        self.assertEqual(failed, {
            (square.CUSTOMERS_DATASET, "INSUFFICIENT_SCOPES"),
            (square.ORDERS_DATASET, "invalid_response"),
        })
        self.assertTrue(any(
            record.dataset == square.PAYMENTS_DATASET and record.source_record == "pay-1" and record.state == "settled"
            for record in outcome.records
        ))
        self.assertFalse(any("hidden" in record.error_class for record in outcome.records if record.error_class))
        self.assertTrue(outcome.failed)
        self.assertFalse(any(
            record.empty and record.dataset in {square.CUSTOMERS_DATASET, square.ORDERS_DATASET, square.PAYMENTS_DATASET}
            for record in outcome.records
        ))

    def test_an_older_time_floor_keeps_the_payments_already_read(self):
        calls = {"n": 0}

        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": [{"id": "LOC1"}]}, None
            if url.endswith("/v2/payments"):
                calls["n"] += 1
                if kwargs["params"]["end_time"] == square._windows(NOW)[0][1]:
                    return 200, {"payments": [{"id": "pay-1", "location_id": "LOC1"}]}, None
                return 400, {"errors": [{"code": "INVALID_TIME"}]}, None
            if "customers/search" in url:
                return 200, {}, None
            if url.endswith("/v2/orders/search") or "bank-accounts" in url or url.endswith("/v2/subscriptions/search"):
                key = "orders" if "orders" in url else "bank_accounts" if "bank-accounts" in url else "subscriptions"
                return 200, {key: []}, None
            if url.endswith("/v2/payouts"):
                return 200, {"payouts": []}, None
            raise AssertionError(url)

        outcome, _calls = run(square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler)
        self.assertEqual(calls["n"], 2)
        self.assertTrue(any(
            record.dataset == square.PAYMENTS_DATASET and record.source_record == "pay-1" and record.state == "settled"
            for record in outcome.records
        ))
        self.assertFalse(any(
            record.dataset == square.PAYMENTS_DATASET and record.state == "failed" for record in outcome.records
        ))

    def test_a_customer_count_with_no_rows_is_not_an_empty_success(self):
        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": []}, None
            if url.endswith("/v2/customers/search"):
                return 200, {"count": 4}, None
            if url.endswith("/v2/payments") or url.endswith("/v2/payouts"):
                key = "payouts" if url.endswith("/v2/payouts") else "payments"
                return 200, {key: []}, None
            key = "bank_accounts" if "bank-accounts" in url else "subscriptions"
            return 200, {key: []}, None

        outcome, _calls = run(square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler)
        failed = [record for record in outcome.records if record.state == "failed"]
        self.assertEqual([(record.dataset, record.error_class) for record in failed], [
            (square.CUSTOMERS_DATASET, "invalid_response"),
        ])
        self.assertFalse(any(record.dataset == square.ORDERS_DATASET for record in outcome.records))
        self.assertFalse(any(
            record.dataset == square.CUSTOMERS_DATASET and record.empty for record in outcome.records
        ))

    def test_a_200_with_no_rows_is_one_answered_empty_fact_and_rows_stay_rows(self):
        """The collector probe's shape: empty object or count 0, and the two datasets that have a row."""
        def handler(method, url, kwargs):
            if url.endswith("/v2/locations"):
                return 200, {"locations": [{"id": "L81F0TS0KMX10"}]}, None
            if url.endswith("/v2/customers/search"):
                return 200, {"count": 0}, None
            if url.endswith("/v2/payments") or url.endswith("/v2/payouts"):
                return 200, {}, None
            if url.endswith("/v2/orders/search"):
                return 200, {}, None
            if url.endswith("/v2/subscriptions/search"):
                return 200, {}, None
            if url.endswith("/v2/bank-accounts"):
                return 200, {"bank_accounts": [{"id": "ba-1"}]}, None
            raise AssertionError(url)

        outcome, _calls = run(square.poll, {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, handler)
        empty = [record for record in outcome.records if record.empty]
        self.assertEqual(
            sorted(record.dataset for record in empty),
            sorted((
                square.CUSTOMERS_DATASET, square.PAYMENTS_DATASET, square.ORDERS_DATASET,
                square.SUBSCRIPTIONS_DATASET, square.PAYOUTS_DATASET,
            )),
        )
        self.assertTrue(all(
            record.payload == {"data": []} and record.state == "settled" and record.source_record == "poll"
            and record.scope is None
            for record in empty
        ))
        self.assertEqual(
            [(record.dataset, record.source_record, record.empty) for record in outcome.records if not record.empty],
            [
                (square.LOCATIONS_DATASET, "L81F0TS0KMX10", False),
                (square.BANK_ACCOUNTS_DATASET, "ba-1", False),
            ],
        )
        self.assertEqual(square.EMPTY_MARKERS[square.PAYMENTS_DATASET], "_empty.payments")

    def _budget_poll(self, handler, cursor, moment, budget):
        clock = getattr(self, "_budget_clock", None)
        if clock is None:
            clock = {"t": 0.0}
            self._budget_clock = clock
            self._budget_gate = RequestBudget(
                clock=lambda: clock["t"],
                sleep=lambda seconds: clock.__setitem__("t", clock["t"] + seconds),
                resolver=lambda host: ["192.0.2.10"], host_interval=0,
            )
        transport = Transport(handler)
        token = self._budget_gate.bind("square", budget)
        try:
            return square.poll(
                {"SQUARE_ACCESS_TOKEN": "token"}, {"SQUARE_ENVIRONMENT": "sandbox"},
                now=moment, timeout=(5, 30), state_cursor=cursor,
                http=Http(transport=transport, timeout=(5, 30)), sleep=lambda seconds: None,
            )
        finally:
            self._budget_gate.unbind(token)

    def test_a_budget_stop_continues_the_window_and_the_later_datasets(self):
        """The next cycle takes the unpaid window, then orders. It does not reread locations."""
        moment = square.HISTORY_FLOOR + timedelta(days=square.WINDOW_DAYS, hours=1)
        windows = square._windows(moment)
        self.assertEqual(len(windows), 2)
        calls = []

        def handler(method, url, kwargs):
            calls.append((url, (kwargs.get("params") or {}).get("end_time")))
            if url.endswith("/v2/locations"):
                return 200, {"locations": [{"id": "LOC1"}]}, None
            if url.endswith("/v2/customers/search"):
                self.assertNotIn("cursor", kwargs["json"])
                return 200, {"customers": [{"id": "cust-1"}], "count": 1}, None
            if url.endswith("/v2/payments") or url.endswith("/v2/payouts"):
                key = "payouts" if url.endswith("/v2/payouts") else "payments"
                return 200, {key: [{"id": f"{key}-{len(calls)}", "location_id": "LOC1"}]}, None
            if url.endswith("/v2/orders/search"):
                self.assertEqual(kwargs["json"]["location_ids"], ["LOC1"])
                return 200, {"orders": [{"id": "ord-1", "location_id": "LOC1"}]}, None
            if url.endswith("/v2/subscriptions/search"):
                return 200, {"subscriptions": []}, None
            if url.endswith("/v2/bank-accounts"):
                return 200, {"bank_accounts": []}, None
            raise AssertionError(url)

        first = self._budget_poll(handler, None, moment, 3)
        self.assertTrue(first.budget_limited)
        self.assertEqual(first.cursor["phase"], square.PAYMENTS_DATASET)
        self.assertEqual(first.cursor["window"], 1)
        self.assertEqual([url.rsplit("/", 1)[-1] for url, _end in calls], ["locations", "search", "payments"])
        self.assertEqual(calls[2][1], windows[0][1])

        self._budget_clock["t"] += 60
        second = self._budget_poll(handler, first.cursor, moment, 3)
        self.assertEqual(second.cursor["phase"], square.BANK_ACCOUNTS_DATASET)
        self.assertEqual(
            [url.rsplit("/", 1)[-1] for url, _end in calls[3:]],
            ["payments", "search", "search"],
        )
        self.assertEqual(calls[3][1], windows[1][1])

        self._budget_clock["t"] += 60
        third = self._budget_poll(handler, second.cursor, moment, 3)
        self.assertEqual(third.cursor, {})
        self.assertFalse(third.budget_limited)
        self.assertEqual(
            [url.rsplit("/", 1)[-1] for url, _end in calls[6:]],
            ["bank-accounts", "payouts", "payouts"],
        )
        self.assertEqual(sum(url.endswith("/v2/locations") for url, _end in calls), 1)
        self.assertTrue(any(record.source_record == "ord-1" for record in second.records))

    def test_a_budget_stop_rereads_the_open_customer_page_only(self):
        calls = []

        def handler(method, url, kwargs):
            body = kwargs.get("json") or {}
            calls.append((url, body.get("cursor")))
            if url.endswith("/v2/locations"):
                return 200, {"locations": [{"id": "LOC1"}]}, None
            if url.endswith("/v2/customers/search"):
                if body.get("cursor") is None:
                    return 200, {"customers": [{"id": "cust-1"}], "cursor": "next", "count": 2}, None
                self.assertEqual(body["cursor"], "next")
                return 200, {"customers": [{"id": "cust-2"}], "count": 2}, None
            if url.endswith("/v2/payments"):
                return 200, {"payments": []}, None
            raise AssertionError(url)

        moment = square.HISTORY_FLOOR + timedelta(days=1)
        first = self._budget_poll(handler, None, moment, 2)
        self.assertEqual(first.cursor["phase"], square.CUSTOMERS_DATASET)
        self.assertEqual(first.cursor["page"], "next")
        self.assertEqual(first.cursor["accepted"], 1)
        self._budget_clock["t"] += 60
        second = self._budget_poll(handler, first.cursor, moment, 2)
        self.assertEqual(calls[2][0].rsplit("/", 1)[-1], "search")
        self.assertEqual(calls[2][1], "next")
        self.assertTrue(any(record.source_record == "cust-2" for record in second.records))
        self.assertFalse(any(record.source_record == "cust-1" for record in second.records))


def _plaid_surface(url, kwargs, *, host, balance=None, liabilities=None, added=None, removed=None):
    """One sandbox or production Plaid response. Sync calls carry no stored cursor."""
    if not url.startswith(host):
        raise AssertionError(url)
    if url.endswith("/accounts/get"):
        return 200, {
            "accounts": [{"account_id": "acc-1", "name": "Checking", "balances": {"current": 4, "iso_currency_code": "USD"}}],
            "item": {"item_id": "item-1", "access_token": "echoed"},
        }, None
    if url.endswith("/accounts/balance/get"):
        return 200, balance if balance is not None else {"accounts": [{
            "account_id": "acc-1", "name": "Checking", "type": "depository", "subtype": "checking",
            "balances": {"current": 9.5, "available": 8, "limit": 0, "iso_currency_code": "USD", "last_updated_datetime": None},
        }], "item": {"item_id": "item-1"}}, None
    if url.endswith("/liabilities/get"):
        return 200, liabilities if liabilities is not None else {
            "accounts": [], "item": {"item_id": "item-1"},
            "liabilities": {"credit": [{
                "account_id": "acc-1",
                "aprs": [{
                    "apr_percentage": 19.99, "apr_type": "purchase_apr",
                    "balance_subject_to_apr": 50, "interest_charge_amount": 1.25,
                }],
                "is_overdue": False,
                "last_payment_amount": 40, "last_payment_date": "2026-12-01",
                "last_statement_balance": 100, "last_statement_issue_date": "2026-11-28",
                "minimum_payment_amount": 25, "next_payment_due_date": "2026-12-28",
            }], "mortgage": [{
                "account_id": "acc-mortgage",
                "interest_rate": {"percentage": 6.25, "type": "fixed"},
                "last_payment_amount": 900, "last_payment_date": "2026-12-01",
                "next_monthly_payment": 1100, "next_payment_due_date": "2027-01-01",
            }], "student": [{
                "account_id": "acc-student", "interest_rate_percentage": 4.5,
                "minimum_payment_amount": 30, "next_payment_due_date": "2027-01-15",
                "last_payment_amount": 30, "last_payment_date": "2026-12-15",
                "last_statement_balance": 800, "last_statement_issue_date": "2026-12-01",
                "is_overdue": False,
            }], "loan": [], "line_of_credit": []},
        }, None
    if url.endswith("/transactions/sync"):
        if "cursor" in kwargs["json"]:
            raise AssertionError(kwargs["json"]["cursor"])
        return 200, {"added": added if added is not None else [
            {"transaction_id": "tx-1", "account_id": "acc-1", "amount": 1.5, "name": "Market", "date": "2026-12-02", "pending": False, "iso_currency_code": "USD"},
            {"transaction_id": "tx-foreign", "account_id": "acc-foreign", "amount": 2, "name": "Other", "date": "2026-12-03", "pending": True, "iso_currency_code": "USD"},
        ], "modified": [], "removed": [] if removed is None else removed, "next_cursor": "done", "has_more": False}, None
    raise AssertionError(url)


class PlaidTests(SimpleTestCase):
    def test_stages_balances_liabilities_removals_and_every_synced_account(self):
        def handler(method, url, kwargs):
            self.assertEqual(method, "POST")
            return _plaid_surface(url, kwargs, host="https://sandbox.plaid.com", removed=[
                {"transaction_id": "tx-old", "account_id": "acc-foreign"},
            ])

        outcome, calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access",
        }, {"PLAID_ENVIRONMENT": "sandbox"}, handler)
        self.assertEqual([urlsplit_path(url) for url in urls(calls)], [
            "/accounts/get", "/accounts/balance/get", "/liabilities/get", "/transactions/sync",
        ])
        item = next(record for record in outcome.records if record.dataset == "item")
        self.assertEqual(redact(item.payload)["access_token"], {"present": True})
        transactions = [record for record in outcome.records if record.dataset == "transaction"]
        self.assertEqual([record.source_record for record in transactions], ["tx-1", "tx-foreign"])
        self.assertIsInstance(transactions[0].payload["amount"], Decimal)
        removed = [record for record in outcome.records if record.dataset == "removed_transaction"]
        self.assertEqual([record.source_record for record in removed], ["tx-old"])
        self.assertEqual(removed[0].payload["account_id"], "acc-foreign")
        balance = next(record for record in outcome.records if record.dataset == "balance")
        self.assertEqual(balance.payload["balances"]["current"], Decimal("9.5"))
        liabilities = {record.source_record: record.payload for record in outcome.records if record.dataset == "liability"}
        self.assertEqual(liabilities["acc-1"]["minimum_payment_amount"], Decimal("25"))
        self.assertEqual(liabilities["acc-mortgage"]["interest_rate"]["percentage"], Decimal("6.25"))
        self.assertEqual(liabilities["acc-student"]["interest_rate_percentage"], Decimal("4.5"))
        apr = next(record for record in outcome.records if record.dataset == "liability_apr")
        self.assertEqual(apr.source_record, "acc-1:0")
        self.assertEqual(apr.payload["apr_percentage"], Decimal("19.99"))
        self.assertEqual(apr.payload["apr_type"], "purchase_apr")
        self.assertTrue(all(record.scope == {"account": "item-1"} for record in outcome.records))
        self.assertEqual(outcome.complete_datasets, frozenset(plaid.DATASETS))
        self._assert_read_surface(liabilities["acc-1"], liabilities["acc-mortgage"], apr.payload, balance.payload)

    def test_production_is_called_and_an_unknown_environment_is_refused(self):
        def handler(method, url, kwargs):
            return _plaid_surface(url, kwargs, host="https://production.plaid.com")

        outcome, calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access",
        }, {"PLAID_ENVIRONMENT": "production"}, handler)
        self.assertTrue(all(url.startswith("https://production.plaid.com/") for url in urls(calls)))
        self.assertTrue(any(record.dataset == "liability" for record in outcome.records))
        with self.assertRaises(PollError) as raised:
            run(plaid.poll, {
                "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access",
            }, {"PLAID_ENVIRONMENT": "development"}, handler)
        self.assertEqual(raised.exception.error_class, "refused_environment")

    def test_a_product_non_response_stages_nothing_and_the_sync_still_stages(self):
        for balance_error, run_error in (
            ("PRODUCT_NOT_READY", None),
            ("ITEM_LOGIN_REQUIRED", "ITEM_LOGIN_REQUIRED"),
        ):
            with self.subTest(balance_error=balance_error):
                def handler(method, url, kwargs):
                    if url.endswith("/accounts/balance/get"):
                        return 400, {"error_code": balance_error, "error_type": "ITEM_ERROR"}, None
                    if url.endswith("/liabilities/get"):
                        return 400, {"error_code": "PRODUCT_NOT_READY", "error_type": "ITEM_ERROR"}, None
                    return _plaid_surface(url, kwargs, host="https://sandbox.plaid.com", removed=[])

                outcome, _ = run(plaid.poll, {
                    "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access",
                }, {"PLAID_ENVIRONMENT": "sandbox"}, handler)
                failed = {(record.dataset, record.error_class) for record in outcome.records if record.state == "failed"}
                self.assertEqual(failed, {("balance", balance_error)} if run_error else set())
                self.assertTrue(any(
                    record.dataset == "transaction" and record.source_record == "tx-foreign"
                    for record in outcome.records
                ))
                self.assertNotIn(plaid.BALANCE_DATASET, outcome.complete_datasets)
                self.assertNotIn(plaid.LIABILITY_DATASET, outcome.complete_datasets)
                self.assertIn(plaid.TRANSACTION_DATASET, outcome.complete_datasets)
                self.assertEqual(outcome.failed, run_error is not None)
                self.assertEqual(outcome.error_class, run_error)

    def test_a_balance_throttle_fails_the_poll(self):
        for status, code in ((429, "RATE_LIMIT_EXCEEDED"), (400, "PRODUCT_NOT_READY")):
            with self.subTest(status=status):
                def handler(method, url, kwargs):
                    if url.endswith("/accounts/balance/get"):
                        return status, {"error_code": code}, {"headers": {"Retry-After": "9"}}
                    return _plaid_surface(url, kwargs, host="https://sandbox.plaid.com")

                with self.assertRaises(PollError) as raised:
                    run(plaid.poll, {
                        "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access",
                    }, {"PLAID_ENVIRONMENT": "sandbox"}, handler)
                self.assertEqual(raised.exception.retry_after, 9)

    def _assert_read_surface(self, credit, mortgage, apr, balance):
        """The staged payloads project through the registered Plaid read catalog."""
        from apps.commondata.collector.project import guard
        from apps.moab import integrations
        from apps.moab.read_models.staged import SURFACES, _fields, _value

        secrets = ["id", "secret", "access"]
        schema = integrations.get("plaid").schema
        expected = {
            "liability": guard(credit, secrets),
            "balance": guard(balance, secrets),
            "liability_apr": guard(apr, secrets),
        }
        checks = {
            "liability": {"minimum_payment_amount": 25.0, "next_payment_due_date": "2026-12-28", "last_statement_balance": 100.0, "last_payment_amount": 40.0},
            "balance": {"current": 9.5, "available": 8.0, "currency": "USD"},
            "liability_apr": {"apr_percentage": 19.99, "apr_type": "purchase_apr", "interest_charge_amount": 1.25},
        }
        for entity, payload in expected.items():
            dataset, spec = SURFACES["plaid"][entity]
            self.assertEqual(dataset, entity)
            projected = {field.name: _value(payload, path, field.type) for field, path in _fields(spec)}
            for name, value in checks[entity].items():
                self.assertEqual(projected[name], value)
            self.assertEqual(
                {field.name for field in schema.entity(entity).fields},
                {"source_record", *projected},
            )
        mortgage_payload = guard(mortgage, secrets)
        _, spec = SURFACES["plaid"]["liability"]
        mortgage_row = {field.name: _value(mortgage_payload, path, field.type) for field, path in _fields(spec)}
        self.assertEqual(mortgage_row["next_monthly_payment"], 1100.0)
        self.assertEqual(mortgage_row["interest_rate"], 6.25)
        self.assertIsNone(mortgage_row["minimum_payment_amount"])


def urlsplit_path(url):
    return "/" + url.split("://", 1)[1].split("/", 1)[1]


# IntuitRestServiceDef.xsd substitutionGroup IntuitObject, in document order. Report is not in the group.
INTUIT_OBJECTS = (
    "RecurringTransaction",
    "Customer",
    "CustomerType",
    "Employee",
    "Vendor",
    "OtherName",
    "Estimate",
    "ChangeOrder",
    "SalesOrder",
    "SalesReceipt",
    "PurchaseOrder",
    "Purchase",
    "BillPayment",
    "Payment",
    "CreditMemo",
    "StatementCharge",
    "ChargeCredit",
    "CreditCardPaymentTxn",
    "ReimburseCharge",
    "PaymentMethod",
    "Term",
    "JournalEntry",
    "Transfer",
    "Deposit",
    "Class",
    "TimeActivity",
    "Item",
    "TaxClassification",
    "TaxCode",
    "TaxPayment",
    "TaxReturn",
    "TaxRate",
    "VendorCredit",
    "VendorPrepayment",
    "SalesRep",
    "InventorySite",
    "Task",
    "UserAlert",
    "VendorType",
    "PriceLevel",
    "Company",
    "CompanyInfo",
    "FixedAsset",
    "RefundReceipt",
    "Account",
    "Preferences",
    "Invoice",
    "EmailDeliveryInfo",
    "Department",
    "Bill",
    "Attachable",
    "InventoryAdjustment",
    "BooleanTypeCustomFieldDefinition",
    "CustomFieldDefinition",
    "DateTypeCustomFieldDefinition",
    "NumberTypeCustomFieldDefinition",
    "StringTypeCustomFieldDefinition",
    "Status",
    "SyncActivity",
    "Budget",
    "TaxAgency",
    "TDSMetadata",
    "CompanyCurrency",
    "ExchangeRate",
    "JournalCode",
    "QbdtEntityIdMapping",
    "MasterAccount",
    "Tag",
)


def qbo_query_entity(query):
    """The entity in ``SELECT * FROM Entity ...``. Payment must not match BillPayment."""
    return query.split(" FROM ", 1)[1].split(" ", 1)[0]


def qbo_rate_windows(now=NOW):
    """Newest 364-day window first, down to last year on the same date.

    Pinned independently of ``quickbooks.exchange_windows``. The exclusive end
    is the day after ``now``, so a rate dated today is inside the newest window.
    The page span matches Square's.
    """
    end = now.astimezone(timezone.utc).date() + timedelta(days=1)
    day = end - timedelta(days=1)
    floor = day.replace(year=day.year - 1)
    windows = []
    while end > floor:
        begin = max(floor, end - timedelta(days=364))
        windows.append((begin, end))
        if begin <= floor:
            break
        end = begin
    return windows


def qbo_expected_rate_query(begin, end, start=1):
    """One ExchangeRate window, pinned independently of ``quickbooks.rate_statement``."""
    return (
        f"SELECT * FROM ExchangeRate WHERE AsOfDate >= '{begin.isoformat()}' "
        f"AND AsOfDate < '{end.isoformat()}' "
        f"STARTPOSITION {start} MAXRESULTS {quickbooks.PAGE_SIZE}"
    )


def qbo_rate_bounds(query):
    begin = date.fromisoformat(query.split("AsOfDate >= '", 1)[1].split("'", 1)[0])
    end = date.fromisoformat(query.split("AsOfDate < '", 1)[1].split("'", 1)[0])
    start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
    return begin, end, start


def qbo_full_sweep_names():
    """Catalog order when every ExchangeRate window is one short page."""
    windows = len(qbo_rate_windows())
    names = []
    for name in INTUIT_OBJECTS:
        names.extend([name] * (windows if name == "ExchangeRate" else 1))
    return names


def qbo_full_sweep_pauses():
    return [quickbooks.PACE_SECONDS] * (len(qbo_full_sweep_names()) - 1)


def qbo_expected_query(entity, start=1):
    """The poller's page, pinned independently of ``quickbooks._statement``.

    ExchangeRate is not this statement. Its pages are ``qbo_expected_rate_query``.
    """
    if entity == "ExchangeRate":
        raise AssertionError("ExchangeRate pages are date windows")
    if entity in {
        "Account", "Class", "CompanyCurrency", "Customer", "CustomerType", "Department",
        "Employee", "Item", "PaymentMethod", "TaxAgency", "TaxCode", "Term",
        "Vendor", "VendorType",
    }:
        clause = " WHERE Active IN (true, false)"
    else:
        clause = ""
    return f"SELECT * FROM {entity}{clause} STARTPOSITION {start} MAXRESULTS {quickbooks.PAGE_SIZE}"


# A RecurringTransaction query row is the nested transaction. The live cycle's first
# row was a Bill and had no top-level Id. Scalar siblings and a MetaData object
# without an Id do not change which nested object supplies the identity.
RECURRING_BILL = {
    "Bill": {
        "Id": "20",
        "SyncToken": "0",
        "VendorRef": {"value": "56", "name": "Books by Bessie"},
        "RealmId": "1234",
    },
}
RECURRING_INVOICE = {
    "domain": "QBO",
    "sparse": False,
    "MetaData": {"CreateTime": "2026-12-01T00:00:00-08:00"},
    "Invoice": {"Id": "9", "DocNumber": "1002"},
}
# A flat row keeps its top-level Id when it also carries nested objects.
CUSTOMER_WITH_NESTING = {
    "Id": "cust-1",
    "DisplayName": "Ada",
    "BillAddr": {"Line1": "1 Main"},
    "MetaData": {"LastUpdatedTime": "2026-01-01T00:00:00-08:00"},
}


def tax_classification_row(index):
    """One authority-catalog row. The sandbox returned 2,243 of these in a single page."""
    name = "Fuel" if index == 1 else f"Class {index}"
    return {
        "Id": str(index),
        "SyncToken": "0",
        "Code": f"TC{index}",
        "Name": name,
        "Description": name,
        "Level": "1",
        "domain": "QBO",
        "sparse": False,
    }


# Intuit's ExchangeRate query example returns this shape: no Id, identified by the currency pair and AsOfDate.
EXCHANGE_RATE_ROW = {
    "SourceCurrencyCode": "EUR",
    "TargetCurrencyCode": "INR",
    "Rate": 70.123456,
    "AsOfDate": "2015-07-07",
    "domain": "QBO",
    "sparse": False,
    "MetaData": {"LastUpdatedTime": "2015-07-07T14:32:52-07:00"},
}


class QuickBooksTests(SimpleTestCase):
    def test_logs_response_id_with_http_status(self):
        logger = "collector.quickbooks"
        responses = self._sandbox({})

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query", "")
            if query.startswith("SELECT * FROM RecurringTransaction "):
                return 200, {"QueryResponse": {}}, {"headers": {"Intuit_Tid": "query-id"}}
            if url.endswith("/preferences"):
                return 404, {}, {"headers": {"INTUIT_TID": "missing-id"}}
            return responses(method, url, kwargs)

        with self.assertLogs(logger, level="INFO") as logged:
            outcome, _ = self._poll(handler)
        self.assertFalse(outcome.failed)
        self.assertEqual([record.getMessage() for record in logged.records], [
            "quickbooks response operation=RecurringTransaction status=200 intuit_tid='query-id'",
            "quickbooks response operation=Preferences status=404 intuit_tid='missing-id'",
        ])

    def test_missing_response_id_keeps_poll_quiet(self):
        with self.assertNoLogs("collector.quickbooks", level="INFO"):
            outcome, _ = self._poll(self._sandbox({}))
        self.assertFalse(outcome.failed)

    def test_refresh_logs_response_id_on_error(self):
        def handler(method, url, kwargs):
            return 400, {"error": "invalid_grant"}, {"headers": {"Intuit_TID": "refresh-id"}}

        http = Http(transport=Transport(handler), timeout=(5, 30))
        with self.assertLogs("collector.quickbooks", level="INFO") as logged:
            with self.assertRaisesRegex(PollError, "qbo_refresh_invalid_grant"):
                _refresh(http, ("client", "secret"), {"refresh_token": "fixture"}, NOW)
        self.assertEqual(
            logged.records[0].getMessage(),
            "quickbooks response operation=token_refresh status=400 intuit_tid='refresh-id'",
        )

    def _poll(self, handler, *, cursor=None, environment="sandbox", sleep=None):
        paused = []

        def record(seconds):
            paused.append(seconds)

        with patch.object(quickbooks, "access_pair", return_value={
            "access_token": "fixture-access", "refresh_token": "fixture-refresh",
        }), patch.object(quickbooks, "_in_window", return_value=True):
            outcome = quickbooks.poll(
                {}, {"QBO_REALM_ID": "1234", "QBO_ENVIRONMENT": environment}, now=NOW, timeout=(5, 30),
                state_cursor=cursor, http=Http(transport=Transport(handler), timeout=(5, 30)),
                sleep=sleep or record, prober=None, connection=None,
            )
        return outcome, paused

    def _sandbox(self, rows_for):
        """One full sandbox cycle. ``rows_for`` replaces the default page of an entity."""
        windows = iter(qbo_rate_windows())

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query:
                entity = qbo_query_entity(query)
                if entity == "ExchangeRate":
                    begin, end = next(windows)
                    self.assertEqual(query, qbo_expected_rate_query(begin, end))
                    rows = rows_for.get(entity, [EXCHANGE_RATE_ROW])
                else:
                    self.assertEqual(query, qbo_expected_query(entity))
                    if entity in rows_for:
                        rows = rows_for[entity]
                    else:
                        rows = [{"Id": entity, "Name": entity}]
                return 200, {"QueryResponse": {entity: rows}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        return handler

    def test_the_intake_is_the_whole_intuit_object_surface(self):
        emitted, unread = emitted_datasets(quickbooks)
        self.assertEqual(unread, [])
        self.assertEqual(emitted, set(quickbooks.DATASETS))
        self.assertEqual(quickbooks.SCHEMA_ENTITIES, INTUIT_OBJECTS)
        self.assertEqual(len(INTUIT_OBJECTS), 68)
        self.assertEqual(quickbooks.DATASETS, tuple(name.lower() for name in INTUIT_OBJECTS))
        self.assertEqual(set(quickbooks.EMPTY_MARKERS), set(quickbooks.DATASETS))
        self.assertTrue(all(
            marker == f"_empty.{name}" for name, marker in quickbooks.EMPTY_MARKERS.items()
        ))
        self.assertEqual(len(quickbooks.DATASETS), len(set(quickbooks.DATASETS)))
        self.assertTrue(all(name.isalpha() and name.islower() and len(name) <= 40 for name in quickbooks.DATASETS))
        self.assertEqual(tuple(name for name, _ in quickbooks.READS), INTUIT_OBJECTS)
        self.assertEqual(
            tuple(name for name, kind in quickbooks.READS if kind == "read"),
            ("CompanyInfo", "Preferences"),
        )
        self.assertEqual(
            {name for name, kind in quickbooks.READS if kind == "query"},
            set(INTUIT_OBJECTS) - {"CompanyInfo", "Preferences"},
        )
        self.assertEqual(quickbooks.UNPAGED_ENTITIES, frozenset({"TaxClassification"}))
        self.assertTrue(quickbooks.UNPAGED_ENTITIES <= set(INTUIT_OBJECTS))
        self.assertTrue(quickbooks.ALL_STATUS_ENTITIES <= set(INTUIT_OBJECTS))
        self.assertIn("Account", quickbooks.ALL_STATUS_ENTITIES)
        self.assertNotIn("ExchangeRate", quickbooks.ALL_STATUS_ENTITIES)
        self.assertNotIn("Invoice", quickbooks.ALL_STATUS_ENTITIES)
        self.assertNotIn("Payment", quickbooks.ALL_STATUS_ENTITIES)
        self.assertTrue(quickbooks.ALL_STATUS_ENTITIES.isdisjoint(quickbooks.READ_PATHS))

    def test_queries_the_sandbox_and_does_not_refresh(self):
        requested = []
        windows = iter(qbo_rate_windows())

        def handler(method, url, kwargs):
            self.assertEqual(method, "GET")
            self.assertTrue(url.startswith("https://sandbox-quickbooks.api.intuit.com/v3/company/1234/"))
            self.assertNotIn("oauth", url)
            self.assertEqual(kwargs["params"]["minorversion"], 75)
            query = kwargs["params"].get("query")
            if query:
                self.assertNotIn("TxnDate", query)
                self.assertNotIn("MetaData", query)
                entity = qbo_query_entity(query)
                requested.append(entity)
                if entity == "ExchangeRate":
                    begin, end = next(windows)
                    self.assertEqual(query, qbo_expected_rate_query(begin, end))
                    self.assertNotIn("ORDERBY", query)
                    self.assertNotIn("Id", query)
                    start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
                    self.assertLess(start, quickbooks.RATE_OFFSET_CAP)
                    return 200, {"QueryResponse": {
                        "ExchangeRate": [EXCHANGE_RATE_ROW], "startPosition": 1, "maxResults": 1,
                    }}, None
                self.assertEqual(query, qbo_expected_query(entity))
                if entity == "CompanyCurrency":
                    return 200, {"QueryResponse": {"CompanyCurrency": [
                        {"Id": "1", "Code": "USD", "Active": True},
                        {"Id": "7", "Code": "GBP", "Active": False},
                    ]}}, None
                return 200, {"QueryResponse": {entity: [{"Id": entity, "Name": entity}]}}, None
            if url.endswith("/companyinfo/1234"):
                requested.append("CompanyInfo")
                return 200, {"CompanyInfo": {"Id": "info-1", "CompanyName": "Fixture"}}, None
            if url.endswith("/preferences"):
                requested.append("Preferences")
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            raise AssertionError(url)

        outcome, paused = self._poll(handler)
        self.assertEqual(requested, qbo_full_sweep_names())
        self.assertEqual(paused, qbo_full_sweep_pauses())
        self.assertFalse(outcome.failed)
        self.assertFalse(outcome.partial)
        self.assertEqual(outcome.cursor, {"index": 0, "start": 1})
        self.assertEqual(outcome.present_sources, {})
        stable = frozenset(name.lower() for name in quickbooks.ALL_STATUS_ENTITIES)
        self.assertEqual(outcome.complete_datasets, stable)
        self.assertTrue(all(record.snapshot for record in outcome.records))
        self.assertEqual(
            {record.dataset for record in outcome.records}, set(quickbooks.DATASETS),
        )
        self.assertTrue(all(record.state == "settled" for record in outcome.records))
        self.assertTrue(all(record.scope == {"account": "1234"} for record in outcome.records))
        self.assertEqual(outcome.secrets, ["fixture-access", "fixture-refresh"])
        invoice = next(record for record in outcome.records if record.dataset == "invoice")
        self.assertEqual(invoice.source_record, "Invoice")
        currencies = {
            record.source_record: record.payload["Active"]
            for record in outcome.records if record.dataset == "companycurrency"
        }
        self.assertEqual(currencies, {"1": True, "7": False})
        rate = next(record for record in outcome.records if record.dataset == "exchangerate")
        self.assertEqual(rate.source_record, "EUR:INR:2015-07-07")
        self.assertNotIn("Id", rate.payload)
        self.assertEqual(rate.payload["SourceCurrencyCode"], "EUR")
        self.assertEqual(rate.payload["TargetCurrencyCode"], "INR")
        self.assertEqual(rate.payload["AsOfDate"], "2015-07-07")
        self.assertEqual(rate.payload["Rate"], Decimal("70.123456"))
        self.assertEqual(
            next(record.source_record for record in outcome.records if record.dataset == "companyinfo"),
            "info-1",
        )
        with self.assertRaisesRegex(PollError, "refused_environment"):
            self._poll(handler, environment="unknown")

    def test_a_full_page_advances_and_a_short_page_moves_on(self):
        account_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "Account")
        starts = []

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "Account":
                self.assertEqual(query, qbo_expected_query("Account", int(
                    query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0],
                )))
                self.assertNotIn("ORDERBY", query)
                self.assertNotIn("TxnDate", query)
                start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
                starts.append(start)
                if start == 1:
                    return 200, {"QueryResponse": {
                        "Account": [{"Id": f"a-{i}"} for i in range(quickbooks.PAGE_SIZE)],
                        "startPosition": 1,
                    }}, None
                return 200, {"QueryResponse": {"Account": [{"Id": "a-last"}], "startPosition": start}}, None
            if query:
                entity = qbo_query_entity(query)
                if entity == "ExchangeRate":
                    return 200, {"QueryResponse": {"ExchangeRate": [EXCHANGE_RATE_ROW]}}, None
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        outcome, _paused = self._poll(handler, cursor={"index": account_at, "start": 1})
        self.assertEqual(starts, [1, 1001])
        accounts = [record for record in outcome.records if record.dataset == "account"]
        self.assertEqual(len(accounts), quickbooks.PAGE_SIZE + 1)
        self.assertEqual(accounts[-1].source_record, "a-last")
        self.assertTrue(all(record.snapshot for record in accounts))
        self.assertTrue(any(record.dataset == "preferences" for record in outcome.records))
        invoices = [record for record in outcome.records if record.dataset == "invoice"]
        self.assertTrue(invoices)
        self.assertTrue(all(record.snapshot for record in invoices))
        # Lists before Account were not read. Account itself starts at page 1, so its
        # enumeration is whole. The skipped lists are not authoritative.
        self.assertFalse(outcome.partial)
        self.assertIn("account", outcome.complete_datasets)
        self.assertNotIn("customer", outcome.complete_datasets)
        self.assertNotIn("invoice", outcome.complete_datasets)
        self.assertEqual(outcome.present_sources, {})
        self.assertEqual(outcome.cursor, {"index": 0, "start": 1, "sweep_grace": True})
        self.assertTrue(quickbooks.continuation_covers_aged_datasets(outcome.cursor))
        self.assertFalse(outcome.failed)

    def test_an_over_page_catalog_finishes_the_entity(self):
        # 2,243 is the sandbox catalog measured against MAXRESULTS 1000.
        catalog = [tax_classification_row(index) for index in range(1, 2244)]
        self.assertEqual(len(catalog), 2243)
        self.assertGreater(len(catalog), quickbooks.PAGE_SIZE)
        rates = [{"Id": f"rate-{index}"} for index in range(quickbooks.PAGE_SIZE + 1)]
        asked = []
        windows = iter(qbo_rate_windows())

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query:
                entity = qbo_query_entity(query)
                if entity == "ExchangeRate":
                    begin, end = next(windows)
                    self.assertEqual(query, qbo_expected_rate_query(begin, end))
                else:
                    self.assertEqual(query, qbo_expected_query(entity))
                if entity in ("TaxClassification", "TaxRate"):
                    start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
                    asked.append((entity, start))
                    self.assertEqual(start, 1)
                    rows = catalog if entity == "TaxClassification" else rates
                    return 200, {"QueryResponse": {
                        entity: rows, "startPosition": 1, "maxResults": len(rows),
                    }}, None
                if entity == "ExchangeRate":
                    return 200, {"QueryResponse": {"ExchangeRate": [EXCHANGE_RATE_ROW]}}, None
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        outcome, paused = self._poll(handler)
        self.assertEqual(asked, [("TaxClassification", 1), ("TaxRate", 1)])
        self.assertEqual(paused, qbo_full_sweep_pauses())
        self.assertFalse(outcome.failed)
        self.assertFalse(outcome.partial)
        self.assertEqual(outcome.cursor, {"index": 0, "start": 1})
        self.assertIn("TaxClassification", quickbooks.SCHEMA_ENTITIES)
        self.assertIn("TaxRate", quickbooks.SCHEMA_ENTITIES)
        self.assertEqual(
            {record.dataset for record in outcome.records}, set(quickbooks.DATASETS),
        )
        self.assertEqual(
            outcome.complete_datasets,
            frozenset(name.lower() for name in quickbooks.ALL_STATUS_ENTITIES),
        )
        staged = [record for record in outcome.records if record.dataset == "taxclassification"]
        self.assertEqual([record.source_record for record in staged], [str(index) for index in range(1, 2244)])
        self.assertEqual(staged[0].payload, catalog[0])
        self.assertTrue(all(
            record.state == "settled" and record.snapshot and record.scope == {"account": "1234"}
            for record in staged
        ))
        rate_rows = [record for record in outcome.records if record.dataset == "taxrate"]
        self.assertEqual(
            [record.source_record for record in rate_rows],
            [f"rate-{index}" for index in range(quickbooks.PAGE_SIZE + 1)],
        )
        self.assertTrue(all(record.state == "settled" for record in rate_rows))

    def test_an_unpaged_catalog_the_size_of_one_page_is_not_fetched_again(self):
        rows = [tax_classification_row(index) for index in range(1, quickbooks.PAGE_SIZE + 1)]
        asked = []

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "TaxClassification":
                start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
                asked.append(start)
                return 200, {"QueryResponse": {
                    "TaxClassification": rows, "startPosition": 1, "maxResults": len(rows),
                }}, None
            if query:
                entity = qbo_query_entity(query)
                if entity == "ExchangeRate":
                    return 200, {"QueryResponse": {"ExchangeRate": [EXCHANGE_RATE_ROW]}}, None
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        outcome, _paused = self._poll(handler)
        self.assertEqual(asked, [1])
        self.assertFalse(outcome.failed)
        self.assertFalse(outcome.partial)
        staged = [record for record in outcome.records if record.dataset == "taxclassification"]
        self.assertEqual(len(staged), quickbooks.PAGE_SIZE)
        self.assertEqual(staged[0].source_record, "1")
        self.assertEqual(staged[-1].source_record, str(quickbooks.PAGE_SIZE))

    def test_a_corrupt_query_shape_fails_the_cycle(self):
        def fails(body):
            def handler(method, url, kwargs):
                return 200, body, None

            with self.assertRaisesRegex(PollError, "invalid_response"):
                self._poll(handler)

        fails(["TaxClassification"])
        fails({"QueryResponse": {"Fault": {"type": "Validation", "Error": []}}})
        fails({"QueryResponse": {"fault": {"type": "SystemFault"}}})
        fails({"QueryResponse": {"RecurringTransaction": {"Id": "1"}}})
        repeated = [{"Id": str(index)} for index in range(1, quickbooks.PAGE_SIZE + 2)]
        repeated[-1] = {"Id": "1"}
        fails({"QueryResponse": {
            "RecurringTransaction": repeated, "startPosition": 1, "maxResults": len(repeated),
        }})

    def test_the_request_budget_resumes_without_dropping_a_type(self):
        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            entity = qbo_query_entity(query)
            return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None

        with patch.object(quickbooks, "REQUEST_BUDGET", 2):
            first, paused = self._poll(handler)
        self.assertEqual(paused, [quickbooks.PACE_SECONDS])
        self.assertEqual(
            [record.dataset for record in first.records],
            ["recurringtransaction", "customer"],
        )
        self.assertTrue(all(record.snapshot for record in first.records))
        self.assertTrue(first.partial)
        self.assertEqual(first.complete_datasets, frozenset())
        self.assertEqual(first.cursor, {"index": 2, "start": 1, "sweep": {"customer": ["Customer"]}})
        with patch.object(quickbooks, "REQUEST_BUDGET", 2):
            second, paused = self._poll(handler, cursor=first.cursor)
        self.assertEqual(paused, [quickbooks.PACE_SECONDS])
        self.assertEqual(
            [record.dataset for record in second.records],
            ["customertype", "employee"],
        )
        self.assertTrue(second.partial)
        self.assertEqual(second.complete_datasets, frozenset())
        self.assertEqual(second.cursor, {
            "index": 4, "start": 1,
            "sweep": {
                "customer": ["Customer"],
                "customertype": ["CustomerType"],
                "employee": ["Employee"],
            },
        })

    def test_the_integration_window_stops_the_sweep_and_the_next_poll_continues(self):
        """The per-integration budget is the same yield as this poller's own cap."""
        from apps.commondata.collector.budget import RequestBudget

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            entity = qbo_query_entity(query)
            return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None

        def limited(cursor=None):
            gate = RequestBudget(host_interval=0, resolver=lambda host: ["192.0.2.10"])
            token = gate.bind("quickbooks", 2)
            try:
                return self._poll(handler, cursor=cursor)
            finally:
                gate.unbind(token)

        first, _paused = limited()
        self.assertFalse(first.failed)
        self.assertTrue(first.partial)
        self.assertEqual(
            [record.dataset for record in first.records],
            ["recurringtransaction", "customer"],
        )
        self.assertEqual(first.cursor, {"index": 2, "start": 1, "sweep": {"customer": ["Customer"]}})
        second, _paused = limited(first.cursor)
        self.assertEqual(
            [record.dataset for record in second.records],
            ["customertype", "employee"],
        )
        self.assertEqual(second.cursor["index"], 4)

    def test_the_wall_clock_budget_yields_and_the_next_poll_continues(self):
        calls = []

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            entity = qbo_query_entity(query)
            calls.append(entity)
            return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None

        with patch.object(quickbooks, "CYCLE_SECONDS", 0):
            first, paused = self._poll(handler)
        self.assertEqual(calls, ["RecurringTransaction"])
        self.assertEqual(paused, [])
        self.assertTrue(first.partial)
        self.assertIsNone(first.resume_after)
        self.assertTrue(quickbooks.continuation_covers_aged_datasets(first.cursor))
        self.assertFalse(quickbooks.continuation_covers_aged_datasets({"index": 0, "start": 1}))
        self.assertFalse(quickbooks.continuation_covers_aged_datasets(None))
        self.assertEqual(first.complete_datasets, frozenset())
        self.assertEqual(first.cursor, {"index": 1, "start": 1, "sweep": {}})
        with patch.object(quickbooks, "CYCLE_SECONDS", 0):
            second, paused = self._poll(handler, cursor=first.cursor)
        self.assertEqual(calls, ["RecurringTransaction", "Customer"])
        self.assertEqual(paused, [])
        self.assertTrue(second.partial)
        self.assertIsNone(second.resume_after)
        self.assertEqual(second.cursor, {
            "index": 2, "start": 1, "sweep": {"customer": ["Customer"]},
        })

    def test_a_refused_type_keeps_the_other_datasets(self):
        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "OtherName":
                return 400, {"Fault": {"Error": [{
                    "Message": "QueryValidationError",
                    "Detail": "invalid context declaration: OtherName",
                    "code": "4001",
                }], "type": "ValidationFault"}}, None
            if query:
                entity = qbo_query_entity(query)
                if entity == "ExchangeRate":
                    return 200, {"QueryResponse": {"ExchangeRate": [EXCHANGE_RATE_ROW]}}, None
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 404, {"Fault": {"Error": [{
                    "Message": "Object Not Found", "Detail": "Preferences is not available", "code": "610",
                }], "type": "ValidationFault"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        outcome, _paused = self._poll(handler)
        self.assertFalse(outcome.failed)
        self.assertIsNone(outcome.error_class)
        shaped = {record.dataset: record for record in outcome.records if record.empty}
        self.assertEqual(set(shaped), {"othername", "preferences"})
        self.assertEqual(shaped["othername"].state, "settled")
        self.assertEqual(shaped["othername"].payload, {"shape": {
            "kind": "unsupported",
            "fault": "QueryValidationError; invalid context declaration: OtherName; 4001",
        }})
        self.assertEqual(shaped["preferences"].payload, {"shape": {
            "kind": "unsupported",
            "fault": "Object Not Found; Preferences is not available; 610",
        }})
        self.assertTrue(all(record.scope == {"account": "1234"} for record in shaped.values()))
        self.assertTrue(all(not record.snapshot for record in shaped.values()))
        self.assertFalse(any(record.state == "failed" for record in outcome.records))
        invoice = next(record for record in outcome.records if record.dataset == "invoice")
        self.assertEqual(invoice.state, "settled")
        self.assertEqual(invoice.payload["Id"], "Invoice")
        self.assertEqual(
            {record.dataset for record in outcome.records}, set(quickbooks.DATASETS),
        )
        self.assertFalse(outcome.partial)
        self.assertEqual(
            outcome.complete_datasets,
            frozenset(name.lower() for name in quickbooks.ALL_STATUS_ENTITIES),
        )
        self.assertFalse(any(record.snapshot for record in outcome.records if record.state == "failed"))

    def test_a_refused_list_is_omitted_and_a_split_page_stays_open(self):
        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "Class":
                return 400, {"Fault": {"Error": [{
                    "Message": "QueryValidationError", "Detail": "Class is not available", "code": "4001",
                }], "type": "ValidationFault"}}, None
            if query:
                entity = qbo_query_entity(query)
                start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
                if entity == "ExchangeRate":
                    page = [EXCHANGE_RATE_ROW] if start == 1 else []
                    return 200, {"QueryResponse": {"ExchangeRate": page, "startPosition": start}}, None
                if entity == "Customer":
                    rows = [{"Id": "A"}, {"Id": "B"}]
                    page = rows[start - 1:start - 1 + quickbooks.PAGE_SIZE]
                    return 200, {"QueryResponse": {"Customer": page, "startPosition": start}}, None
                page = [{"Id": entity}] if start == 1 else []
                return 200, {"QueryResponse": {entity: page, "startPosition": start}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        with patch.object(quickbooks, "PAGE_SIZE", 1), patch.object(quickbooks, "REQUEST_BUDGET", 3):
            first, _paused = self._poll(handler)
        self.assertTrue(first.partial)
        self.assertEqual(first.complete_datasets, frozenset())
        self.assertEqual(first.cursor["index"], 1)
        self.assertEqual(first.cursor["start"], 2)
        self.assertEqual(first.cursor["open"], ["A"])
        self.assertNotIn("customer", first.cursor["sweep"])
        second, _paused = self._poll(handler, cursor=first.cursor)
        self.assertFalse(second.partial)
        self.assertTrue(second.failed)
        self.assertEqual(second.cursor, {"index": 0, "start": 1, "sweep_grace": True})
        self.assertTrue(quickbooks.continuation_covers_aged_datasets(first.cursor))
        self.assertTrue(quickbooks.continuation_covers_aged_datasets(second.cursor))
        self.assertNotIn("class", second.complete_datasets)
        self.assertIn("customer", second.complete_datasets)
        self.assertNotIn("invoice", second.complete_datasets)
        self.assertEqual(set(second.present_sources), {"customer"})
        self.assertEqual(second.present_sources["customer"], frozenset({"A"}))
        self.assertEqual(
            [record.source_record for record in second.records if record.dataset == "customer"],
            ["B"],
        )
        self.assertTrue(all(record.snapshot for record in second.records if record.dataset == "invoice"))
        self.assertTrue(any(record.dataset == "class" and record.state == "failed" for record in second.records))

    def test_unsupported_and_empty_are_shape_and_the_next_sweep_stages_rows(self):
        """A realm without the data is shape. The next response that has rows is staged.

        Fault 4001 that only says the entity is not available stays a failed read:
        that phrase is not evidence the type is absent. A parser fault stays one too.
        Both sweeps still request every catalog entity.
        """
        phase = {"rows": False}
        requested = []

        def fault(message, detail, code):
            return 400, {"Fault": {"Error": [{
                "Message": message, "Detail": detail, "code": code,
            }], "type": "ValidationFault"}}, None

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query:
                entity = qbo_query_entity(query)
                requested.append(entity)
                if not phase["rows"] and entity == "ChangeOrder":
                    return fault(
                        "Invalid query",
                        "available for Intuit Enterprise Suite and Advanced sku with Construction addon",
                        "9347",
                    )
                if not phase["rows"] and entity == "FixedAsset":
                    return fault(
                        "Invalid query",
                        "QueryValidationError: Metadata not found for Entity: FixedAsset",
                        "4001",
                    )
                if not phase["rows"] and entity == "SalesRep":
                    return fault("QueryValidationError", "not in this company", "4001")
                if not phase["rows"] and entity == "SalesOrder":
                    return 200, {"QueryResponse": {"SalesOrder": [], "startPosition": 1}}, None
                if not phase["rows"] and entity == "Invoice":
                    return fault("QueryParserError", "unexpected token", "4000")
                if entity == "ExchangeRate":
                    return 200, {"QueryResponse": {"ExchangeRate": [EXCHANGE_RATE_ROW]}}, None
                row_id = {
                    "ChangeOrder": "co-1", "FixedAsset": "fa-1", "SalesRep": "rep-1",
                    "SalesOrder": "so-1", "Invoice": "inv-1",
                }.get(entity, entity)
                return 200, {"QueryResponse": {entity: [{"Id": row_id}]}}, None
            if url.endswith("/preferences"):
                requested.append("Preferences")
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                requested.append("CompanyInfo")
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        first, _paused = self._poll(handler)
        self.assertTrue(first.failed)
        self.assertFalse(first.partial)
        shaped = {record.dataset: record for record in first.records if record.empty}
        self.assertEqual(set(shaped), {"changeorder", "fixedasset", "salesrep", "salesorder"})
        self.assertEqual(shaped["changeorder"].payload["shape"]["kind"], "unsupported")
        self.assertIn("9347", shaped["changeorder"].payload["shape"]["fault"])
        self.assertIn("metadata not found", shaped["fixedasset"].payload["shape"]["fault"].lower())
        self.assertIn("not in this company", shaped["salesrep"].payload["shape"]["fault"].lower())
        self.assertEqual(shaped["salesorder"].payload, {"shape": {"kind": "empty"}})
        self.assertTrue(all(record.state == "settled" and not record.snapshot for record in shaped.values()))
        failed = [record for record in first.records if record.state == "failed"]
        self.assertEqual([record.dataset for record in failed], ["invoice"])
        self.assertEqual(failed[0].error_class, "QueryParserError; unexpected token; 4000")
        self.assertIsNone(failed[0].payload)
        self.assertFalse(failed[0].empty)
        self.assertEqual(requested, qbo_full_sweep_names())

        phase["rows"] = True
        second, _paused = self._poll(handler)
        self.assertEqual(requested, qbo_full_sweep_names() * 2)
        self.assertFalse(any(record.empty or record.state == "failed" for record in second.records))
        staged = {
            record.dataset: record for record in second.records
            if record.dataset in {"changeorder", "fixedasset", "salesrep", "salesorder", "invoice"}
        }
        self.assertEqual(staged["changeorder"].source_record, "co-1")
        self.assertEqual(staged["fixedasset"].source_record, "fa-1")
        self.assertEqual(staged["salesrep"].source_record, "rep-1")
        self.assertEqual(staged["salesorder"].source_record, "so-1")
        self.assertEqual(staged["invoice"].source_record, "inv-1")
        self.assertTrue(all(record.snapshot and record.state == "settled" for record in staged.values()))
        self.assertEqual(second.refreshed_datasets, frozenset())

    def test_authentication_and_throttle_fail_the_cycle(self):
        def denied(method, url, kwargs):
            return 401, {"fault": {"error": [{
                "message": "AuthenticationFailed", "detail": "Token revoked", "code": "3200",
            }], "type": "AUTHENTICATION"}}, None

        with self.assertRaisesRegex(PollError, "AuthenticationFailed"):
            self._poll(denied)

        def throttled(method, url, kwargs):
            return 429, "", {"headers": {"Retry-After": "60"}}

        with self.assertRaises(PollError) as caught:
            self._poll(throttled)
        self.assertEqual(caught.exception.error_class, "HTTP_429")
        self.assertEqual(caught.exception.retry_after, 60)

        def down(method, url, kwargs):
            return 500, {"Fault": {"Error": [{"Message": "SystemFailure", "code": "10000"}], "type": "SystemFault"}}, None

        with self.assertRaisesRegex(PollError, "HTTP_500"):
            self._poll(down)

    def test_a_duplicate_id_or_a_mismatched_page_is_invalid(self):
        def duplicate(method, url, kwargs):
            return 200, {"QueryResponse": {"RecurringTransaction": [{"Id": "1"}, {"Id": "1"}]}}, None

        with self.assertRaisesRegex(PollError, "invalid_response"):
            self._poll(duplicate)

        def misplaced(method, url, kwargs):
            return 200, {"QueryResponse": {
                "RecurringTransaction": [{"Id": "1"}], "startPosition": 9,
            }}, None

        with self.assertRaisesRegex(PollError, "invalid_response"):
            self._poll(misplaced)

        def other_company(method, url, kwargs):
            return 200, {"QueryResponse": {"RecurringTransaction": [{"Id": "1", "RealmId": "9999"}]}}, None

        with self.assertRaisesRegex(PollError, "conflicting_scope"):
            self._poll(other_company)

        def duplicate_wrappers(method, url, kwargs):
            row = {"Bill": {"Id": "20", "SyncToken": "0"}}
            return 200, {"QueryResponse": {"RecurringTransaction": [row, {"Bill": {"Id": "20"}}]}}, None

        with self.assertRaisesRegex(PollError, "invalid_response"):
            self._poll(duplicate_wrappers)

        def wrapper_realm(method, url, kwargs):
            return 200, {"QueryResponse": {"RecurringTransaction": [
                {"Bill": {"Id": "20", "RealmId": "9999"}},
            ]}}, None

        with self.assertRaisesRegex(PollError, "conflicting_scope"):
            self._poll(wrapper_realm)

        def wrapper_parent_realm(method, url, kwargs):
            return 200, {"QueryResponse": {"RecurringTransaction": [
                {"RealmId": "9999", "Bill": {"Id": "20"}},
            ]}}, None

        with self.assertRaisesRegex(PollError, "conflicting_scope"):
            self._poll(wrapper_parent_realm)

    def test_a_wrapper_row_uses_the_nested_id_and_keeps_the_row(self):
        outcome, paused = self._poll(self._sandbox({
            "RecurringTransaction": [RECURRING_BILL, RECURRING_INVOICE],
            "Customer": [CUSTOMER_WITH_NESTING],
        }))
        self.assertFalse(outcome.failed)
        self.assertFalse(outcome.partial)
        self.assertEqual(outcome.cursor, {"index": 0, "start": 1})
        self.assertEqual(paused, qbo_full_sweep_pauses())
        self.assertEqual(
            outcome.complete_datasets,
            frozenset(name.lower() for name in quickbooks.ALL_STATUS_ENTITIES),
        )
        wrappers = [record for record in outcome.records if record.dataset == "recurringtransaction"]
        self.assertEqual(
            [record.source_record for record in wrappers],
            ["Bill:20", "Invoice:9"],
        )
        self.assertEqual(wrappers[0].payload, RECURRING_BILL)
        self.assertEqual(wrappers[1].payload, RECURRING_INVOICE)
        self.assertNotIn("Id", wrappers[0].payload)
        self.assertEqual(wrappers[0].payload["Bill"]["Id"], "20")
        self.assertTrue(all(record.state == "settled" and record.snapshot for record in wrappers))
        self.assertTrue(all(record.scope == {"account": "1234"} for record in wrappers))
        customer = next(record for record in outcome.records if record.dataset == "customer")
        self.assertEqual(customer.source_record, "cust-1")
        self.assertEqual(customer.payload, CUSTOMER_WITH_NESTING)
        for dataset in ("account", "invoice", "payment"):
            record = next(item for item in outcome.records if item.dataset == dataset)
            self.assertEqual(record.source_record, dataset.capitalize())
            self.assertEqual(record.payload["Id"], dataset.capitalize())
            self.assertEqual(record.state, "settled")
        rate = next(record for record in outcome.records if record.dataset == "exchangerate")
        self.assertEqual(rate.source_record, "EUR:INR:2015-07-07")

    def test_a_row_with_no_id_fails_that_entity_and_the_cycle_continues(self):
        # No Id on the row and none on the nested transaction.
        outcome, _paused = self._poll(self._sandbox({
            "RecurringTransaction": [{"Bill": {"DocNumber": "1001", "VendorRef": {"value": "56"}}}],
        }))
        self._assert_only_recurring_failed(outcome)

        # Two nested objects each have an Id, so the row does not name one identity.
        outcome, _paused = self._poll(self._sandbox({
            "RecurringTransaction": [{"Bill": {"Id": "20"}, "Invoice": {"Id": "9"}}],
        }))
        self._assert_only_recurring_failed(outcome)

        # A row that is not an object has no identity either.
        outcome, _paused = self._poll(self._sandbox({
            "RecurringTransaction": ["Bill"],
        }))
        self._assert_only_recurring_failed(outcome)

    def _assert_only_recurring_failed(self, outcome):
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.error_class, "invalid_response")
        self.assertFalse(outcome.partial)
        self.assertEqual(outcome.cursor, {"index": 0, "start": 1})
        self.assertEqual(
            outcome.complete_datasets,
            frozenset(name.lower() for name in quickbooks.ALL_STATUS_ENTITIES),
        )
        refused = [record for record in outcome.records if record.state == "failed"]
        self.assertEqual([
            (record.dataset, record.source_record, record.error_class, record.scope, record.payload)
            for record in refused
        ], [("recurringtransaction", "1234", "invalid_response", {"account": "1234"}, None)])
        self.assertFalse(refused[0].snapshot)
        self.assertEqual(
            {record.dataset for record in outcome.records}, set(quickbooks.DATASETS),
        )
        for dataset in ("customer", "account", "invoice", "payment"):
            record = next(item for item in outcome.records if item.dataset == dataset)
            self.assertEqual(record.state, "settled")
            self.assertEqual(record.source_record, dataset.capitalize())

    def test_exchange_rate_identity_follows_the_documented_row(self):
        rate_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "ExchangeRate")
        second = {
            "SourceCurrencyCode": "USD",
            "TargetCurrencyCode": "CAD",
            "Rate": 1.279541,
            "AsOfDate": "2021-12-16",
            "MetaData": {"LastUpdatedTime": "2021-12-16T12:01:08-08:00"},
        }

        windows = iter(qbo_rate_windows())

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "ExchangeRate":
                begin, end = next(windows)
                self.assertEqual(query, qbo_expected_rate_query(begin, end))
                self.assertNotIn("ORDERBY", query)
                return 200, {"QueryResponse": {
                    "ExchangeRate": [EXCHANGE_RATE_ROW, second], "startPosition": 1,
                }}, None
            if query:
                entity = qbo_query_entity(query)
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "preferences"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "company", "CompanyName": "Fixture"}}, None
            raise AssertionError(url)

        outcome, _paused = self._poll(handler, cursor={"index": rate_at, "start": 1})
        rates = [record for record in outcome.records if record.dataset == "exchangerate"]
        self.assertEqual(
            [record.source_record for record in rates],
            ["EUR:INR:2015-07-07", "USD:CAD:2021-12-16"],
        )
        self.assertTrue(all("Id" not in record.payload for record in rates))
        self.assertFalse(outcome.failed)

        def missing_date(method, url, kwargs):
            query = kwargs["params"].get("query")
            if not query:
                raise AssertionError(url)
            entity = qbo_query_entity(query)
            if entity == "ExchangeRate":
                row = dict(EXCHANGE_RATE_ROW)
                row.pop("AsOfDate")
                row["Id"] = "rate-1"
                return 200, {"QueryResponse": {"ExchangeRate": [row]}}, None
            return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None

        outcome, _paused = self._poll(missing_date, cursor={"index": rate_at, "start": 1})
        self.assertTrue(outcome.failed)
        refused = [record for record in outcome.records if record.dataset == "exchangerate"]
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0].state, "failed")
        self.assertEqual(refused[0].error_class, "invalid_response")
        self.assertNotEqual(refused[0].source_record, "rate-1")
        journal = next(record for record in outcome.records if record.dataset == "journalcode")
        self.assertEqual(journal.state, "settled")
        self.assertEqual(journal.source_record, "JournalCode")

    def test_exchange_windows_use_the_square_bound(self):
        windows = quickbooks.exchange_windows(NOW)
        self.assertEqual(windows, qbo_rate_windows())
        self.assertEqual(quickbooks.RATE_WINDOW_DAYS, square.WINDOW_DAYS)
        self.assertEqual(windows[0][1], date(2026, 12, 17))
        self.assertEqual(windows[0][0], date(2026, 12, 17) - timedelta(days=364))
        self.assertEqual(windows[-1][0], date(2025, 12, 16))
        self.assertTrue(all(begin < end for begin, end in windows))
        self.assertLess(quickbooks.RATE_OFFSET_CAP, 100_000)

    def test_exchange_rate_windows_stage_each_identity_once(self):
        """A full page splits the range. A repeated identity is the same row."""
        rate_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "ExchangeRate")
        page_size = 2
        day = date(2026, 12, 16)
        begin = day - timedelta(days=3)
        end = day + timedelta(days=1)

        def rate(source, target, on):
            return {
                "SourceCurrencyCode": source,
                "TargetCurrencyCode": target,
                "Rate": 1,
                "AsOfDate": on,
                "domain": "QBO",
                "sparse": False,
            }

        rows = [
            rate("EUR", "INR", "2026-12-16"),
            rate("USD", "CAD", "2026-12-16"),
            rate("GBP", "USD", "2026-12-14"),
            rate("USD", "EUR", "2026-12-14"),
        ]
        queries = []

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "ExchangeRate":
                window_begin, window_end, start = qbo_rate_bounds(query)
                self.assertEqual(query, qbo_expected_rate_query(window_begin, window_end, start))
                self.assertNotIn("ORDERBY", query)
                self.assertLess(start, quickbooks.RATE_OFFSET_CAP)
                queries.append((window_begin, window_end, start))
                matched = [
                    row for row in rows
                    if window_begin.isoformat() <= row["AsOfDate"] < window_end.isoformat()
                ]
                page = matched[start - 1:start - 1 + page_size]
                return 200, {"QueryResponse": {
                    "ExchangeRate": page, "startPosition": start, "maxResults": len(page),
                }}, None
            if query:
                entity = qbo_query_entity(query)
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        cursor = {
            "index": rate_at, "start": 1, "sweep": {"customer": ["A"]},
            "rates": [[begin.isoformat(), end.isoformat(), 1]],
        }
        with patch.object(quickbooks, "PAGE_SIZE", page_size):
            outcome, _paused = self._poll(handler, cursor=cursor)
        self.assertEqual(queries[0], (begin, end, 1))
        self.assertTrue(all(start < quickbooks.RATE_OFFSET_CAP for _, _, start in queries))
        self.assertIn((day, day + timedelta(days=1), 1), queries)
        self.assertIn((date(2026, 12, 14), date(2026, 12, 15), 1), queries)
        self.assertTrue(all(
            start == 1 or (window_end - window_begin).days == 1
            for window_begin, window_end, start in queries
        ))
        self.assertFalse(outcome.failed)
        self.assertFalse(outcome.partial)
        self.assertEqual(outcome.cursor, {"index": 0, "start": 1, "sweep_grace": True})
        self.assertIn("customer", outcome.complete_datasets)
        rates = [record for record in outcome.records if record.dataset == "exchangerate"]
        self.assertEqual(
            [record.source_record for record in rates],
            [
                "EUR:INR:2026-12-16",
                "USD:CAD:2026-12-16",
                "GBP:USD:2026-12-14",
                "USD:EUR:2026-12-14",
            ],
        )
        self.assertEqual(len(rates), len({record.source_record for record in rates}))
        self.assertTrue(all(
            record.state == "settled" and record.scope == {"account": "1234"} for record in rates
        ))
        self.assertFalse(any(record.empty for record in rates))

    def test_an_offset_cap_on_a_wide_window_splits_instead_of_failing(self):
        rate_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "ExchangeRate")
        day = date(2026, 12, 16)
        begin = day - timedelta(days=3)
        end = day + timedelta(days=1)
        fault = {"Fault": {"Error": [{
            "Message": "QueryValidationError",
            "Detail": "Pagination offset exceeds the maximum allowed limit",
            "code": "4001",
        }], "type": "ValidationFault"}}

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "ExchangeRate":
                window_begin, window_end, start = qbo_rate_bounds(query)
                self.assertEqual(start, 1)
                self.assertLess(start, quickbooks.RATE_OFFSET_CAP)
                if (window_end - window_begin).days > 1:
                    return 400, fault, None
                if window_begin == day:
                    row = {
                        "SourceCurrencyCode": "EUR", "TargetCurrencyCode": "INR",
                        "Rate": 1, "AsOfDate": day.isoformat(),
                    }
                    return 200, {"QueryResponse": {"ExchangeRate": [row], "startPosition": 1}}, None
                return 200, {"QueryResponse": {"ExchangeRate": [], "startPosition": 1}}, None
            if query:
                entity = qbo_query_entity(query)
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        cursor = {
            "index": rate_at, "start": 1, "sweep": {},
            "rates": [[begin.isoformat(), end.isoformat(), 1]],
        }
        outcome, _paused = self._poll(handler, cursor=cursor)
        self.assertFalse(outcome.failed)
        self.assertFalse(any(
            record.dataset == "exchangerate" and record.state == "failed" for record in outcome.records
        ))
        rates = [record for record in outcome.records if record.dataset == "exchangerate"]
        self.assertEqual([record.source_record for record in rates], ["EUR:INR:2026-12-16"])
        self.assertTrue(rates[0].snapshot)
        self.assertFalse(rates[0].empty)

    def test_a_full_day_stops_before_the_offset_cap(self):
        rate_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "ExchangeRate")
        day = date(2026, 12, 16)
        rows = [
            {
                "SourceCurrencyCode": f"C{index}", "TargetCurrencyCode": "EUR",
                "Rate": 1, "AsOfDate": day.isoformat(),
            }
            for index in range(6)
        ]
        starts = []

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "ExchangeRate":
                _begin, _end, start = qbo_rate_bounds(query)
                self.assertLess(start, 4)
                starts.append(start)
                page = rows[start - 1:start - 1 + 2]
                return 200, {"QueryResponse": {"ExchangeRate": page, "startPosition": start}}, None
            if query:
                entity = qbo_query_entity(query)
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        cursor = {
            "index": rate_at, "start": 1, "sweep": {},
            "rates": [[day.isoformat(), (day + timedelta(days=1)).isoformat(), 1]],
        }
        with patch.object(quickbooks, "PAGE_SIZE", 2), patch.object(quickbooks, "RATE_OFFSET_CAP", 4):
            outcome, _paused = self._poll(handler, cursor=cursor)
        self.assertEqual(starts, [1, 3])
        rates = [record for record in outcome.records if record.dataset == "exchangerate" and record.state == "settled"]
        self.assertEqual(len(rates), 4)
        refused = [record for record in outcome.records if record.dataset == "exchangerate" and record.state == "failed"]
        self.assertEqual(len(refused), 1)
        self.assertIn("LIST-10418", refused[0].error_class)
        self.assertIn("pagination offset exceeds", refused[0].error_class)
        self.assertFalse(refused[0].empty)
        self.assertTrue(outcome.failed)
        journal = next(record for record in outcome.records if record.dataset == "journalcode")
        self.assertEqual(journal.state, "settled")

    def test_a_stopped_rate_walk_resumes_the_remaining_window(self):
        rate_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "ExchangeRate")
        day = date(2026, 12, 16)
        older = day - timedelta(days=1)
        windows = [
            [day.isoformat(), (day + timedelta(days=1)).isoformat(), 1],
            [older.isoformat(), day.isoformat(), 1],
        ]
        seen = []

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "ExchangeRate":
                begin, end, start = qbo_rate_bounds(query)
                self.assertEqual(start, 1)
                seen.append((begin, end))
                row = {
                    "SourceCurrencyCode": "EUR", "TargetCurrencyCode": "INR",
                    "Rate": 1, "AsOfDate": begin.isoformat(),
                }
                return 200, {"QueryResponse": {"ExchangeRate": [row], "startPosition": 1}}, None
            if query:
                entity = qbo_query_entity(query)
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        cursor = {
            "index": rate_at, "start": 1, "sweep": {"customer": ["A"]}, "rates": windows,
        }
        with patch.object(quickbooks, "REQUEST_BUDGET", 1):
            first, _paused = self._poll(handler, cursor=cursor)
        self.assertTrue(first.partial)
        self.assertEqual(seen, [(day, day + timedelta(days=1))])
        self.assertEqual(first.cursor["start"], 1)
        self.assertEqual(first.cursor["rates"], [windows[1]])
        self.assertIs(first.cursor["rate_found"], True)
        self.assertEqual(first.cursor["sweep"]["customer"], ["A"])
        self.assertNotIn("untrusted", first.cursor)
        second, _paused = self._poll(handler, cursor=first.cursor)
        self.assertEqual(seen, [(day, day + timedelta(days=1)), (older, day)])
        self.assertFalse(second.partial)
        self.assertFalse(second.failed)
        self.assertIn("customer", second.complete_datasets)
        self.assertEqual(second.present_sources["customer"], frozenset({"A"}))
        rates = [record for record in second.records if record.dataset == "exchangerate"]
        self.assertEqual([record.source_record for record in rates], [f"EUR:INR:{older.isoformat()}"])
        self.assertFalse(any(record.empty for record in rates))

    def test_an_old_exchange_rate_offset_restarts_inside_the_cap(self):
        rate_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "ExchangeRate")
        starts = []

        def handler(method, url, kwargs):
            query = kwargs["params"].get("query")
            if query and qbo_query_entity(query) == "ExchangeRate":
                begin, end, start = qbo_rate_bounds(query)
                self.assertEqual(query, qbo_expected_rate_query(begin, end, start))
                self.assertLess(start, quickbooks.RATE_OFFSET_CAP)
                starts.append(start)
                return 200, {"QueryResponse": {"ExchangeRate": [], "startPosition": start}}, None
            if query:
                entity = qbo_query_entity(query)
                return 200, {"QueryResponse": {entity: [{"Id": entity}]}}, None
            if url.endswith("/preferences"):
                return 200, {"Preferences": {"Id": "pref-1"}}, None
            if "/companyinfo/" in url:
                return 200, {"CompanyInfo": {"Id": "info-1"}}, None
            raise AssertionError(url)

        outcome, _paused = self._poll(handler, cursor={
            "index": rate_at, "start": 379001, "sweep": {"customer": ["A"]},
        })
        self.assertEqual(starts[0], 1)
        self.assertEqual(starts, [1] * len(qbo_rate_windows()))
        self.assertFalse(outcome.failed)
        self.assertFalse(outcome.partial)
        self.assertNotIn("untrusted", outcome.cursor)
        self.assertIn("customer", outcome.complete_datasets)
        self.assertEqual(outcome.present_sources["customer"], frozenset({"A"}))
        empty = [record for record in outcome.records if record.dataset == "exchangerate"]
        self.assertEqual(len(empty), 1)
        self.assertTrue(empty[0].empty)
        self.assertEqual(empty[0].payload, {"shape": {"kind": "empty"}})
        self.assertEqual(empty[0].state, "settled")

    def test_a_rate_walk_that_already_found_rows_does_not_record_an_empty_tail(self):
        rate_at = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "ExchangeRate")
        day = date(2026, 12, 16)
        outcome, _paused = self._poll(
            lambda method, url, kwargs: (
                (200, {"QueryResponse": {"ExchangeRate": [], "startPosition": 1}}, None)
                if (kwargs["params"].get("query") or "").startswith("SELECT")
                else (200, {"Preferences": {"Id": "pref-1"}}, None)
                if url.endswith("/preferences")
                else (200, {"CompanyInfo": {"Id": "info-1"}}, None)
            ),
            cursor={
                "index": rate_at, "start": 1, "sweep": {},
                "rate_found": True,
                "rates": [[day.isoformat(), (day + timedelta(days=1)).isoformat(), 1]],
            },
        )
        self.assertFalse(any(
            record.dataset == "exchangerate" and (record.empty or record.state == "failed")
            for record in outcome.records
        ))

    def test_shape_fault_text_follows_the_response(self):
        self.assertFalse(quickbooks._shape_fault_text(
            "pagination offset exceeds the maximum allowed limit; LIST-10418",
        ))
        self.assertFalse(quickbooks._shape_fault_text(
            "QueryValidationError; pagination offset exceeds the maximum allowed limit; 4001",
        ))
        self.assertTrue(quickbooks._shape_fault_text(
            "Invalid query; QueryValidationError: Metadata not found for Entity: FixedAsset; 4001",
        ))
        self.assertTrue(quickbooks._shape_fault_text(
            "available for Intuit Enterprise Suite and Advanced sku with Construction addon; 9347",
        ))
        self.assertTrue(quickbooks._shape_fault_text("invalid context declaration: OtherName"))
        self.assertTrue(quickbooks._shape_fault_text("not in this company"))
        self.assertFalse(quickbooks._shape_fault_text("QueryValidationError; Class is not available; 4001"))
        self.assertFalse(quickbooks._shape_fault_text("QueryParserError; unexpected token; 4000"))
        self.assertFalse(quickbooks._shape_fault_text("HTTP_500"))
        self.assertTrue(quickbooks._shape_fault_text("Object Not Found; Preferences is not available; 610"))
        self.assertFalse(quickbooks._shape_fault_text("something 6100 not found"))
        self.assertIsNone(quickbooks.shape_observation("HTTP_500", None, None))
        self.assertIsNone(quickbooks.shape_observation(
            "pagination offset exceeds the maximum allowed limit; LIST-10418", None, None,
        ))
        self.assertEqual(quickbooks.shape_observation(None, "empty", None), "empty")
        self.assertEqual(
            quickbooks.shape_observation(
                "Metadata not found for Entity: FixedAsset", None, None,
            ),
            "Metadata not found for Entity: FixedAsset",
        )
        self.assertEqual(
            quickbooks.shape_observation(None, "unsupported", "sku"),
            "sku",
        )

    def test_unordered_pages_continue_past_a_fully_repeated_page_after_resume(self):
        invoice_index = next(index for index, (name, _) in enumerate(quickbooks.READS) if name == "Invoice")
        starts = []

        def handler(method, url, kwargs):
            query = kwargs["params"]["query"]
            start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
            self.assertEqual(query, qbo_expected_query("Invoice", start))
            starts.append(start)
            rows = [{"Id": "2"}, {"Id": "1"}] if start in (1, 3) else [{"Id": "3"}]
            return 200, {"QueryResponse": {"Invoice": rows, "startPosition": start}}, None

        with patch.object(quickbooks, "PAGE_SIZE", 2):
            with patch.object(quickbooks, "REQUEST_BUDGET", 1):
                first, _ = self._poll(handler, cursor={"index": invoice_index, "start": 1})
            with patch.object(quickbooks, "REQUEST_BUDGET", 2):
                second, _ = self._poll(handler, cursor=first.cursor)
        self.assertEqual(starts, [1, 3, 5])
        self.assertEqual([record.source_record for record in first.records], ["2", "1"])
        self.assertEqual([record.source_record for record in second.records], ["3"])


ORIGINAL_SIX = (
    "junglestem/jstem-devops",
    "junglestem/stemcell-canopy",
    "junglestem/stemcell-moab",
    "junglestem/jstem-busops",
    "junglestem/canopy",
    "junglestem/prism",
)


def github_repo_path(url):
    if "/repos/" not in url:
        return "", ""
    parts = url.split("/repos/", 1)[1].split("/")
    if len(parts) < 2:
        return "", ""
    return f"{parts[0]}/{parts[1]}", "/".join(parts[2:])


def _branch_detail(name, sha, **extra):
    """A get-a-branch body. The list entry has neither ``_links`` nor ``commit.commit``."""
    body = {
        "name": name,
        "commit": {"sha": sha, "commit": {"message": sha}},
        "_links": {
            "self": f"https://api.github.com/branches/{name}",
            "html": f"https://github.com/branches/{name}",
        },
        "protected": False,
    }
    body.update(extra)
    return body


def quiet_github_repo(url):
    """One repository with nothing open, nothing merged, and no Actions runs."""
    full, kind = github_repo_path(url)
    if not full:
        raise AssertionError(url)
    if kind == "pulls" or kind.startswith("pulls/"):
        return 200, [], None
    if kind in {"branches", "commits"}:
        return 200, [], None
    if kind == "actions/runs":
        return 200, {"total_count": 0, "workflow_runs": []}, None
    if kind.startswith("actions/runs/"):
        return 200, {"jobs": [], "total_count": 0}, None
    if kind:
        raise AssertionError(url)
    owner, repo = full.split("/", 1)
    return 200, {"default_branch": "main", "full_name": full, "name": repo, "owner": {"login": owner}}, None


class GitHubTests(SimpleTestCase):
    def test_one_repository_fails_alone(self):
        def handler(method, url, kwargs):
            self.assertEqual(kwargs["headers"]["User-Agent"], "agora-collector/1")
            if url.endswith("/user/repos"):
                self.assertEqual(kwargs["params"]["page"], 1)
                return 200, [{"full_name": name} for name in ORIGINAL_SIX], None
            full, kind = github_repo_path(url)
            if full == "junglestem/stemcell-moab" and kind == "":
                return 500, {}, None
            return quiet_github_repo(url)

        outcome, calls = run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        self.assertTrue(outcome.failed)
        self.assertTrue(any(record.state == "failed" and record.source_record == "stemcell-moab" for record in outcome.records))
        self.assertTrue(any(record.dataset == "repository" and record.state == "settled" for record in outcome.records))
        self.assertTrue(all(record.scope == {"account": "junglestem"} for record in outcome.records))
        self.assertFalse(any("stemcell-agora" in url for url in urls(calls)))
        requested = {github_repo_path(url)[0] for url in urls(calls) if "/repos/" in url}
        self.assertEqual(requested, set(ORIGINAL_SIX))
        canopy_gates = [record.source_record for record in outcome.records if record.dataset == "gate"]
        self.assertEqual(sorted(canopy_gates), sorted(f"stemcell-canopy:{name}" for name in github.FACTORY_FIVE))
        self.assertTrue(any(record.dataset == "main_ci" and record.source_record == "stemcell-canopy" for record in outcome.records))
        self.assertFalse(any(record.dataset in {"gate", "main_ci"} and record.source_record.startswith("jstem-devops") for record in outcome.records))
        with self.assertRaises(NotConfigured):
            run(github.poll, {"GITHUB_TOKEN": ""}, {}, handler)

    def test_discovery_reads_every_page_and_skips_a_repeated_name(self):
        def handler(method, url, kwargs):
            self.assertNotIn("not-listed", url)
            if url.endswith("/user/repos"):
                self.assertEqual(kwargs["params"]["per_page"], github.REPO_PAGE)
                self.assertEqual(kwargs["params"]["affiliation"], "owner,collaborator,organization_member")
                page = kwargs["params"]["page"]
                if page == 1:
                    return 200, [{"full_name": f"junglestem/repo-{index}"} for index in range(github.REPO_PAGE)], None
                if page == 2:
                    return 200, [
                        {"full_name": "junglestem/repo-0"},
                        {"full_name": "junglestem/stemcell-agora"},
                    ], None
                self.fail("discovery did not stop")
            return quiet_github_repo(url)

        outcome, calls = run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        pages = [kwargs["params"]["page"] for _, url, kwargs in calls if url.endswith("/user/repos")]
        self.assertEqual(pages, [1, 2])
        agora = [record for record in outcome.records if record.dataset == "repository" and record.source_record == "stemcell-agora"]
        self.assertEqual(len(agora), 1)
        self.assertEqual(agora[0].state, "settled")
        self.assertEqual(sum(record.dataset == "repository" and record.source_record == "repo-0" for record in outcome.records), 1)
        repo_gets = [url for url in urls(calls) if url.endswith("/repos/junglestem/repo-0")]
        self.assertEqual(repo_gets, ["https://api.github.com/repos/junglestem/repo-0"])

    def test_same_slug_in_two_admitted_accounts_has_distinct_sources(self):
        def handler(method, url, kwargs):
            if url.endswith("/user/repos"):
                return 200, [{"full_name": "one/shared"}, {"full_name": "two/shared"}], None
            return quiet_github_repo(url)

        for accounts, sources in (
            (["one", "two"], {"one/shared", "two/shared"}),
            (["one"], {"shared", "two/shared"}),
        ):
            with self.subTest(accounts=accounts):
                outcome, _ = run(
                    github.poll, {"GITHUB_TOKEN": "token"}, {}, handler, target_scope={"account": accounts},
                )
                self.assertEqual(
                    {record.source_record for record in outcome.records if record.dataset == "repository"},
                    sources,
                )

    def test_a_repeated_full_page_does_not_loop(self):
        def handler(method, url, kwargs):
            if url.endswith("/user/repos"):
                return 200, [{"full_name": f"junglestem/repo-{index}"} for index in range(github.REPO_PAGE)], None
            raise AssertionError(url)

        with self.assertRaises(PollError) as caught:
            run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        self.assertEqual(caught.exception.error_class, "invalid_response")

    def test_a_newly_discovered_repo_is_polled_end_to_end(self):
        def handler(method, url, kwargs):
            params = kwargs["params"] or {}
            page = params.get("page")
            if url.endswith("/user/repos"):
                return 200, [{"full_name": "junglestem/stemcell-agora"}], None
            full, kind = github_repo_path(url)
            self.assertEqual(full, "junglestem/stemcell-agora")
            if not kind:
                return 200, {"default_branch": "main", "full_name": full}, None
            if kind == "pulls":
                self.assertEqual(kwargs["headers"]["Accept"], "application/vnd.github.full+json")
                if params["state"] == "open":
                    if page == 1:
                        return 200, [{"number": i} for i in range(1, 101)], None
                    return 200, [{"number": 101, "head": {"sha": "pull-sha"},
                                  "body_text": "description", "body_html": "<p>description</p>"}], None
                self.assertNotIn("base", params)
                merged = [{"number": i, "merged_at": "2026-01-01", "base": {"ref": "main"}}
                          for i in range(102, 202)]
                return 200, merged if page == 1 else [{"number": 202, "state": "closed"}], None
            if kind == "branches":
                return 200, [{"name": "main", "commit": {"sha": "main-sha"}},
                             {"name": "feature", "commit": {"sha": "feature-sha"}}], None
            if kind.startswith("branches/"):
                name = unquote(kind.removeprefix("branches/"))
                sha = {"main": "main-sha", "feature": "feature-sha"}[name]
                return 200, _branch_detail(name, sha), None
            if kind == "commits":
                return 200, [{"sha": params["sha"]}, {"sha": "ancestor"}], None
            if kind == "actions/runs":
                self.assertNotIn("head_sha", params)
                runs = [{"id": i, "head_sha": "main-sha"} for i in range(1, 101)]
                return 200, {"total_count": 101, "workflow_runs": runs if page == 1 else [
                    {"id": 101, "head_sha": "pull-sha"},
                ]}, None
            if kind.endswith("/jobs"):
                self.assertEqual(params["filter"], "all")
                jobs = [{"id": i} for i in range(1, 101)] if page == 1 else [{"id": 101}]
                if kind == "actions/runs/101/jobs":
                    return 200, {"total_count": 101, "jobs": jobs}, None
                return 200, {"total_count": 0, "jobs": []}, None
            if kind.endswith("/check-suites"):
                return 200, {"total_count": int(kind == "commits/pull-sha/check-suites")}, None
            if kind.endswith("/check-runs"):
                self.assertEqual(params["filter"], "all")
                rows = [{"id": i} for i in range(1, 101)] if page == 1 else [{"id": 101}]
                if kind == "commits/pull-sha/check-runs":
                    return 200, {"total_count": 101, "check_runs": rows}, None
                return 200, {"total_count": 0, "check_runs": []}, None
            raise AssertionError(url)

        outcome, _ = run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        self.assertFalse(outcome.failed)
        staged = {(row.dataset, row.source_record): row.payload for row in outcome.records}
        self.assertEqual(staged["open_count", "stemcell-agora"], {"number": 101})
        self.assertEqual(staged["merges", "stemcell-agora"], {"count": 10})
        self.assertEqual(staged["pull", "stemcell-agora#101"]["body_text"], "description")
        self.assertEqual(staged["pull", "stemcell-agora#101"]["body_html"], "<p>description</p>")
        self.assertEqual(staged["pull", "stemcell-agora#202"]["state"], "closed")
        self.assertIn(("pull", "stemcell-agora#201"), staged)
        self.assertEqual(staged["branch", "stemcell-agora:feature"]["_links"]["self"], "https://api.github.com/branches/feature")
        self.assertEqual(staged["branch", "stemcell-agora:main"]["commit"]["commit"]["message"], "main-sha")
        self.assertIn(("branch", "stemcell-agora:feature"), staged)
        self.assertIn(("commit", "stemcell-agora:ancestor"), staged)
        self.assertIn(("commit", "stemcell-agora:feature-sha"), staged)
        self.assertIn(("workflow_run", "stemcell-agora:101"), staged)
        self.assertIn(("workflow_job", "stemcell-agora:pull-sha:1"), staged)
        self.assertIn(("workflow_job", "stemcell-agora:pull-sha:101"), staged)
        self.assertIn(("check_run", "stemcell-agora:101"), staged)
        self.assertEqual({row.scope["account"] for row in outcome.records}, {"junglestem"})
        self.assertFalse({"gate", "main_ci"} & {row.dataset for row in outcome.records})

    def test_a_detail_only_branch_field_survives_staging(self):
        listed = [
            {"name": "main", "commit": {"sha": "main-sha", "url": "https://api.github.com/commits/main-sha"}, "protected": True},
            {"name": "feature/widget", "commit": {"sha": "feature-sha", "url": "https://api.github.com/commits/feature-sha"}, "protected": False},
        ]
        details = {
            "main": _branch_detail("main", "main-sha", protected=True, protection={
                "enabled": True,
                "required_pull_request_reviews": {"required_approving_review_count": 1},
            }),
            "feature/widget": _branch_detail("feature/widget", "feature-sha"),
        }
        for row in listed:
            self.assertNotIn("_links", row)
            self.assertNotIn("commit", row["commit"])
            self.assertNotIn("protection", row)

        def handler(method, url, kwargs):
            if url.endswith("/user/repos"):
                return 200, [{"full_name": "junglestem/example"}], None
            full, kind = github_repo_path(url)
            self.assertEqual(full, "junglestem/example")
            if kind == "branches":
                return 200, listed, None
            if kind.startswith("branches/"):
                name = unquote(kind.removeprefix("branches/"))
                if name == "feature/widget":
                    self.assertIn("/branches/feature%2Fwidget", url)
                return 200, details[name], None
            if kind.endswith("/check-suites"):
                return 200, {"total_count": 0}, None
            return quiet_github_repo(url)

        outcome, calls = run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        self.assertFalse(outcome.failed)
        staged = {(row.dataset, row.source_record): row.payload for row in outcome.records}
        main = staged["branch", "example:main"]
        widget = staged["branch", "example:feature/widget"]
        self.assertEqual(main["_links"]["self"], details["main"]["_links"]["self"])
        self.assertEqual(main["commit"]["commit"]["message"], "main-sha")
        self.assertEqual(main["protection"]["required_pull_request_reviews"]["required_approving_review_count"], 1)
        self.assertEqual(widget["_links"]["self"], "https://api.github.com/branches/feature/widget")
        self.assertEqual(widget["commit"]["sha"], "feature-sha")
        self.assertNotEqual(main, listed[0])
        self.assertIn("https://api.github.com/repos/junglestem/example/branches/feature%2Fwidget", urls(calls))
        self.assertIn("https://api.github.com/repos/junglestem/example/branches/main", urls(calls))

    def test_check_runs_walk_suites_when_the_ref_listing_is_capped(self):
        def handler(method, url, kwargs):
            params = kwargs["params"] or {}
            if url.endswith("/user/repos"):
                return 200, [{"full_name": "junglestem/example"}], None
            _, kind = github_repo_path(url)
            if kind == "branches":
                return 200, [{"name": "main", "commit": {"sha": "abc"}}], None
            if kind.startswith("branches/"):
                return 200, _branch_detail("main", "abc"), None
            if kind == "commits/abc/check-suites":
                if params["per_page"] == 1:
                    return 200, {"total_count": 1001}, None
                start = (params["page"] - 1) * 100 + 1
                return 200, {"total_count": 1001, "check_suites": [
                    {"id": suite_id} for suite_id in range(start, min(start + 100, 1002))
                ]}, None
            if kind.startswith("check-suites/"):
                self.assertEqual(params["filter"], "all")
                suite_id = int(kind.split("/")[1])
                return 200, {"total_count": 1, "check_runs": [{"id": suite_id}]}, None
            return quiet_github_repo(url)

        outcome, _ = run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        self.assertFalse(outcome.failed)
        self.assertEqual(
            {row.payload["id"] for row in outcome.records if row.dataset == "check_run"},
            set(range(1, 1002)),
        )

    def test_a_discovered_repo_fails_alone(self):
        def handler(method, url, kwargs):
            self.assertNotIn("hidden-repo", url)
            self.assertNotIn("stemcell-moab", url)
            if url.endswith("/user/repos"):
                return 200, [
                    {"full_name": "junglestem/stemcell-agora"},
                    {"full_name": "junglestem/prism"},
                ], None
            full, kind = github_repo_path(url)
            if full == "junglestem/stemcell-agora" and kind == "":
                return 500, {}, None
            return quiet_github_repo(url)

        outcome, calls = run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        failed = [record for record in outcome.records if record.dataset == "repository" and record.state == "failed"]
        self.assertEqual([(record.source_record, record.error_class, record.scope) for record in failed], [
            ("stemcell-agora", "HTTP_500", {"account": "junglestem"}),
        ])
        self.assertTrue(any(
            record.dataset == "repository" and record.source_record == "prism" and record.state == "settled"
            for record in outcome.records
        ))
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.error_class, "HTTP_500")
        self.assertTrue(any(url.endswith("/repos/junglestem/prism") for url in urls(calls)))

    def test_named_checks_apply_to_canopy_and_moab_only(self):
        def jobs(names, failing=()):
            return {"total_count": len(names), "jobs": [
                {"id": index + 1, "name": name, "status": "completed", "conclusion": "failure" if name in failing else "success"}
                for index, name in enumerate(names)
            ]}

        def handler(method, url, kwargs):
            self.assertNotIn("jstem-devops", url)
            if url.endswith("/user/repos"):
                return 200, [{"full_name": name} for name in (
                    "junglestem/stemcell-canopy", "junglestem/stemcell-moab", "junglestem/stemcell-agora",
                )], None
            full, kind = github_repo_path(url)
            slug = full.split("/", 1)[1]
            if kind == "":
                return 200, {"default_branch": "main", "full_name": full, "owner": {"login": "junglestem"}}, None
            if kind == "pulls" and kwargs["params"]["state"] == "open":
                return 200, [{"number": 1, "head": {"sha": f"{slug}-pull"}}], None
            if kind == "pulls":
                return 200, [], None
            if kind == "branches":
                return 200, [{"name": "main", "commit": {"sha": f"{slug}-main"}}], None
            if kind.startswith("branches/"):
                return 200, _branch_detail("main", f"{slug}-main"), None
            if kind == "actions/runs":
                return 200, {"total_count": 2, "workflow_runs": [
                    {"id": 1, "head_sha": f"{slug}-main"},
                    {"id": 2, "head_sha": f"{slug}-pull"},
                ]}, None
            if kind.startswith("actions/runs/") and kind.endswith("/jobs"):
                if "stemcell-moab" in url:
                    return 200, jobs(github.FACTORY_FIVE, failing={"contracts"}), None
                return 200, jobs(github.FACTORY_FIVE), None
            if kind.endswith("/check-suites"):
                return 200, {"total_count": 0}, None
            if kind.endswith("/check-runs"):
                return 200, {"total_count": 0, "check_runs": []}, None
            return quiet_github_repo(url)

        outcome, calls = run(github.poll, {"GITHUB_TOKEN": "token"}, {}, handler)
        gates = {record.source_record: record.payload for record in outcome.records if record.dataset == "gate"}
        self.assertEqual(set(gates), {f"{slug}:{name}" for slug in ("stemcell-canopy", "stemcell-moab") for name in github.FACTORY_FIVE})
        self.assertEqual(gates["stemcell-canopy:contracts"]["pulls"], ["success"])
        self.assertEqual(gates["stemcell-moab:contracts"]["pulls"], ["failure"])
        self.assertEqual(gates["stemcell-moab:tests"]["pulls"], ["success"])
        main = {record.source_record: record.payload["conclusion"] for record in outcome.records if record.dataset == "main_ci"}
        self.assertEqual(main, {"stemcell-canopy": "success", "stemcell-moab": "failure"})
        self.assertFalse(any(record.source_record.startswith("stemcell-agora") and record.dataset in {"gate", "main_ci"} for record in outcome.records))


class GoDaddyTests(SimpleTestCase):
    def test_reads_the_whole_zone(self):
        paused = []

        def handler(method, url, kwargs):
            self.assertEqual(method, "GET")
            self.assertTrue(kwargs["headers"]["Authorization"].startswith("sso-key "))
            if url.endswith("/v1/domains"):
                return 200, [{"domain": "Example.com", "status": "ACTIVE"}], None
            self.assertTrue(url.endswith("/records"))
            self.assertNotIn("/records/A", url)
            return 200, [{"type": "TXT", "name": "@", "data": "hello"}], None

        outcome = godaddy.poll(
            {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, now=NOW, timeout=(5, 30), state_cursor=None,
            http=Http(transport=Transport(handler), timeout=(5, 30)), sleep=lambda seconds: paused.append(seconds), prober=None,
        )
        self.assertEqual(paused, [godaddy.PACE_SECONDS])
        self.assertTrue(any(record.dataset == "dns_record" and record.payload["type"] == "TXT" for record in outcome.records))
        self.assertTrue(any(record.source_record == "example.com" for record in outcome.records))

    def test_a_429_keeps_the_server_wait_and_stops_the_cycle(self):
        def handler(method, url, kwargs):
            self.assertTrue(url.endswith("/v1/domains"))
            return 429, "", {"headers": {"Retry-After": "90", "RateLimit-Reset": "30"}}

        with self.assertRaises(PollError) as caught:
            run(godaddy.poll, {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, handler)
        self.assertEqual(caught.exception.error_class, "HTTP_429")
        self.assertEqual(caught.exception.retry_after, 90)

    def test_rate_limit_headers_are_logged_on_success_and_on_429(self):
        window = {"RateLimit-Limit": "600", "RateLimit-Remaining": "599", "RateLimit-Reset": "800"}

        def handler(method, url, kwargs):
            if url.endswith("/v1/domains"):
                return 200, [{"domain": "example.com", "status": "ACTIVE"}], {"headers": window}
            self.assertTrue(url.endswith("/records"))
            return 200, [{"type": "A", "name": "@", "data": "1.2.3.4"}], {"headers": window}

        captured = StringIO()
        # Redirect the deployed handler without changing logger levels or routing.
        for log_handler in logging.getLogger(godaddy.__name__).handlers:
            self.enterContext(patch.object(log_handler, "stream", captured))
        outcome, _calls = run(godaddy.poll, {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, handler)
        text = captured.getvalue()
        self.assertIn("status=200 limit=600 remaining=599 reset=800 path=/v1/domains", text)
        self.assertIn("status=200 limit=600 remaining=599 reset=800 path=/v1/domains/example.com/records", text)
        self.assertEqual(outcome.rate_limit, {"limit": 600, "remaining": 599, "reset_seconds": 800})

        def limited(method, url, kwargs):
            self.assertTrue(url.endswith("/v1/domains"))
            return 429, "", {"headers": {"RateLimit-Limit": "600", "RateLimit-Remaining": "0", "RateLimit-Reset": "1399"}}

        with self.assertRaises(PollError) as caught:
            run(godaddy.poll, {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, limited)
        self.assertGreaterEqual(caught.exception.retry_after, 1399)
        self.assertEqual(caught.exception.rate_limit, {"limit": 600, "remaining": 0, "reset_seconds": 1399})
        self.assertIn("status=429 limit=600 remaining=0 reset=1399 path=/v1/domains", captured.getvalue())

    def test_a_429_without_a_stated_wait_uses_the_published_window(self):
        def handler(method, url, kwargs):
            return 429, "", None

        with self.assertRaises(PollError) as caught:
            run(godaddy.poll, {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, handler)
        self.assertEqual(caught.exception.retry_after, godaddy.WINDOW_SECONDS)

    def test_a_closed_window_continues_the_same_domains_later(self):
        def handler(method, url, kwargs):
            if url.endswith("/v1/domains"):
                return 200, [
                    {"domain": "a.example", "status": "ACTIVE"},
                    {"domain": "b.example", "status": "ACTIVE"},
                ], {"headers": {"RateLimit-Limit": "600", "RateLimit-Remaining": "1", "RateLimit-Reset": "1399"}}
            self.assertTrue(url.endswith("/a.example/records"))
            return 200, [{"type": "A", "name": "@", "data": "1"}], {
                "headers": {"RateLimit-Limit": "600", "RateLimit-Remaining": "0", "RateLimit-Reset": "1399"},
            }

        outcome, calls = run(godaddy.poll, {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, handler)
        self.assertEqual(sum(url.endswith("/records") for _, url, _kwargs in calls), 1)
        self.assertEqual(outcome.resume_after, 1399)
        self.assertEqual(outcome.cursor["pending"], ["b.example"])
        self.assertTrue(outcome.cursor["list_done"])
        self.assertTrue(any(record.dataset == "domain" and record.source_record == "b.example" for record in outcome.records))
        self.assertFalse(any(record.source_record.startswith("b.example:") for record in outcome.records))

        def resume(method, url, kwargs):
            self.assertTrue(url.endswith("/b.example/records"))
            self.assertFalse(url.endswith("/v1/domains"))
            return 200, [{"type": "TXT", "name": "@", "data": "kept"}], {
                "headers": {"RateLimit-Limit": "600", "RateLimit-Remaining": "500", "RateLimit-Reset": "100"},
            }

        continued, calls = run(
            godaddy.poll, {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, resume, cursor=outcome.cursor,
        )
        self.assertEqual(continued.cursor, {})
        self.assertIsNone(continued.resume_after)
        self.assertFalse(any(url.endswith("/v1/domains") for url in urls(calls)))
        self.assertTrue(any(record.payload.get("type") == "TXT" for record in continued.records))

    def test_a_sweep_past_the_window_budget_keeps_every_domain(self):
        def handler(method, url, kwargs):
            self.assertTrue(url.endswith("/v1/domains"))
            return 200, [
                {"domain": "a.example", "status": "ACTIVE"},
                {"domain": "b.example", "status": "ACTIVE"},
            ], {"headers": {"RateLimit-Limit": "600", "RateLimit-Remaining": "50", "RateLimit-Reset": "400"}}

        with patch.object(godaddy, "WINDOW_REQUESTS", 1):
            outcome, calls = run(godaddy.poll, {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}, {}, handler)
        self.assertEqual(len(calls), 1)
        self.assertEqual(outcome.cursor["pending"], ["a.example", "b.example"])
        self.assertEqual(outcome.resume_after, 400)
        self.assertEqual(
            sorted(record.source_record for record in outcome.records if record.dataset == "domain"),
            ["a.example", "b.example"],
        )


class PorkbunTests(SimpleTestCase):
    def test_domain_read_failure_backs_off_only_when_the_dataset_is_unserved(self):
        for second_status in (200, 500):
            with self.subTest(second_status=second_status):
                def handler(method, url, kwargs):
                    path = url.removeprefix(porkbun.HOST)
                    if path == "/domain/listAll":
                        return 200, {"status": "SUCCESS", "domains": [
                            {"domain": "a.test", "notLocal": 1}, {"domain": "b.test", "notLocal": 1},
                        ]}, None
                    if path == "/domain/getNs/a.test":
                        return 500, {}, None
                    if path == "/domain/getNs/b.test" and second_status == 500:
                        return 500, {}, None
                    return 200, {"status": "SUCCESS"}, None

                outcome, _ = run(porkbun.poll, {
                    "PORKBUN_API_KEY": "key", "PORKBUN_SECRET_API_KEY": "secret",
                }, {}, handler)
                nameservers = {
                    record.source_record: record.state for record in outcome.records if record.dataset == "nameservers"
                }
                self.assertEqual(nameservers, {"a.test": "failed", "b.test": "failed" if second_status == 500 else "settled"})
                self.assertEqual(outcome.failed, second_status == 500)
                self.assertEqual(outcome.error_class, "HTTP_500" if second_status == 500 else None)

    def test_ssl_bare_forbidden_is_reasked_and_retry_after_is_honored(self):
        responses = iter([
            (403, {}, None),
            (200, {"status": "SUCCESS", "publickey": "public"}, None),
            (403, {"code": "INVALID_API_KEY"}, None),
            (403, {}, {"headers": {"Retry-After": "90"}}),
        ])

        def handler(method, url, kwargs):
            if url.endswith("/domain/listAll"):
                return 200, {"status": "SUCCESS", "domains": [{"domain": "a.test", "notLocal": 1}]}, None
            if url.endswith("/ssl/retrieve/a.test"):
                return next(responses)
            return 200, {"status": "SUCCESS"}, None

        credentials = {"PORKBUN_API_KEY": "key", "PORKBUN_SECRET_API_KEY": "secret"}
        quiet, _ = run(porkbun.poll, credentials, {}, handler)
        self.assertFalse(quiet.failed)
        self.assertNotIn("ssl_bundle", {record.dataset for record in quiet.records})
        recovered, _ = run(porkbun.poll, credentials, {}, handler)
        self.assertIn("ssl_bundle", {record.dataset for record in recovered.records})
        failed, _ = run(porkbun.poll, credentials, {}, handler)
        self.assertTrue(failed.failed)
        self.assertEqual(failed.error_class, "HTTP_403")
        with self.assertRaises(PollError) as raised:
            run(porkbun.poll, credentials, {}, handler)
        self.assertEqual(raised.exception.retry_after, 90)

    def test_wide_poll_keeps_labels_zones_and_per_domain_reads(self):
        responses = {
            "/domain/getNs": {"ns": ["ns1.example.test"]},
            "/domain/getUrlForwarding": {"forwards": [{"location": "https://example.test"}]},
            "/email/getForwards": {"forwards": [], "dnsConfigured": False},
            "/domain/getGlue": {"glue": [{"host": "ns1.example.test", "v4": ["192.0.2.1"], "v6": []}]},
            "/dns/getDnssecRecords": {"records": {"1234": {"keyTag": "1234", "digest": "digest"}}},
            "/ssl/retrieve": {"certificatechain": "public chain", "publickey": "public key", "privatekey": "tls-material"},
        }
        labels = [{"id": "1", "name": "production"}]
        zone = [{"type": kind, "name": "local.test", "content": "data"} for kind in ("NS", "TXT", "CAA")]

        def handler(method, url, kwargs):
            self.assertEqual(method, "POST")
            path = url.removeprefix(porkbun.HOST)
            if path == "/domain/listAll":
                self.assertEqual(kwargs["json"]["includeLabels"], "yes")
                return 200, {"status": "SUCCESS", "domains": [
                    {"domain": "local.test", "status": "ACTIVE", "notLocal": 0, "labels": labels},
                    {"domain": "external.test", "status": "ACTIVE", "notLocal": 1},
                    {"domain": "disabled.test", "status": "ACTIVE", "notLocal": 0},
                ]}, None
            route, domain = path.rsplit("/", 1)
            if domain == "disabled.test":
                return 403, {"code": "API_ACCESS_DISABLED"}, None
            if route == "/dns/retrieve":
                self.assertEqual(domain, "local.test")
                return 200, {"status": "SUCCESS", "records": zone}, None
            return 200, {"status": "SUCCESS", **responses[route]}, None

        outcome, calls = run(porkbun.poll, {"PORKBUN_API_KEY": "key", "PORKBUN_SECRET_API_KEY": "secret"}, {}, handler)
        self.assertFalse(outcome.partial)
        rows = {(record.dataset, record.source_record): record for record in outcome.records}
        self.assertEqual(rows["domain", "local.test"].payload["labels"], labels)
        self.assertEqual(rows["dns_access", "disabled.test"].payload["api_access"], False)
        self.assertEqual([record.payload for record in outcome.records if record.dataset == "dns_record"], zone)
        self.assertNotIn(porkbun.HOST + "/dns/retrieve/external.test", urls(calls))
        for dataset, route in porkbun.DOMAIN_READS:
            for domain in ("local.test", "external.test"):
                self.assertIn(f"{porkbun.HOST}{route}/{domain}", urls(calls))
                record = rows[dataset, domain]
                self.assertEqual(record.state, "settled")
                for field, value in responses[route].items():
                    if field != "privatekey":
                        self.assertEqual(record.payload[field], value)
            self.assertFalse(rows[dataset, "disabled.test"].payload["api_access"])
        dumped = json.dumps([record.payload for record in outcome.records])
        self.assertNotIn("tls-material", dumped)
        self.assertNotIn("secret", dumped)


class UniFiTests(SimpleTestCase):
    def test_api_key_mode_reads_statistics_for_every_device_state(self):
        """Offline and updating devices are asked. A 404 is a failed row. A 200 is staged."""
        offline = "33333333-3333-3333-3333-333333333333"
        updating = "55555555-5555-5555-5555-555555555555"

        def handler(method, url, kwargs):
            self.assertNotIn("X-API-Key", json.dumps({key: value for key, value in kwargs.items() if key != "headers"}))
            if url.endswith("/v1/sites"):
                return 200, {"data": [{"id": SITE, "name": "Home"}], "totalCount": 1}, None
            if url.endswith("/devices"):
                return 200, {"data": [
                    {"id": DEVICE, "name": "switch", "state": "online"},
                    {"id": offline, "name": "ap", "state": "offline"},
                    {"id": updating, "name": "bridge", "state": "updating"},
                ], "totalCount": 3}, None
            if url.endswith("/clients"):
                return 200, {"data": [{"id": "44444444-4444-4444-4444-444444444444", "name": "phone"}], "totalCount": 1}, None
            if url.endswith("/statistics/latest"):
                if offline in url:
                    return 404, {"error": "unavailable"}, None
                return 200, {"uptimeSec": 5 if DEVICE in url else 1}, None
            if url.endswith(f"/devices/{offline}"):
                return 404, {"error": "unavailable"}, None
            return 200, {"firmwareVersion": "1.2.3"}, None

        outcome, calls = run(
            unifi_home.poll, {"UNIFI_HOME_API_KEY": "key"}, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler,
            target_scope={"site": SITE},
        )
        self.assertFalse(outcome.failed)
        self.assertIsNone(outcome.error_class)
        self.assertTrue(any(
            record.dataset == "device_detail" and record.source_record == f"{SITE}:{offline}"
            and record.state == "failed"
            for record in outcome.records
        ))
        statistic_urls = [url for url in urls(calls) if url.endswith("/statistics/latest")]
        self.assertEqual(sorted(statistic_urls), sorted(
            f"https://unifi.example.test/proxy/network/integration/v1/sites/{SITE}/devices/{device}/statistics/latest"
            for device in (DEVICE, offline, updating)
        ))
        self.assertTrue(any(record.dataset == "client" and record.payload["name"] == "phone" for record in outcome.records))
        settled = {
            record.source_record: record.payload
            for record in outcome.records
            if record.dataset == "device_statistics" and record.state == "settled"
        }
        self.assertEqual(settled[f"{SITE}:{DEVICE}"]["uptimeSec"], 5)
        self.assertEqual(settled[f"{SITE}:{updating}"]["uptimeSec"], 1)
        failed = next(
            record for record in outcome.records
            if record.dataset == "device_statistics" and record.source_record == f"{SITE}:{offline}"
        )
        self.assertEqual(failed.state, "failed")
        self.assertEqual(failed.error_class, "HTTP_404")

    def test_a_device_list_past_fifty_pages_is_staged_whole(self):
        """``totalCount`` is followed to the end. The old 50-page cap failed the list closed."""
        count = 51

        def device_id(index):
            return f"{index:08x}-2222-2222-2222-222222222222"

        def handler(method, url, kwargs):
            if url.endswith("/v1/sites"):
                return 200, {"data": [{"id": SITE, "name": "Home"}], "totalCount": 1}, None
            if url.endswith("/devices"):
                offset = kwargs["params"]["offset"]
                self.assertEqual(kwargs["params"]["limit"], 1)
                self.assertLess(offset, count)
                return 200, {
                    "data": [{"id": device_id(offset), "name": f"d{offset}", "state": "offline"}],
                    "totalCount": count,
                }, None
            if url.endswith("/clients"):
                return 200, {"data": [], "totalCount": 0}, None
            return 200, {"uptimeSec": 1, "firmwareVersion": "1.2.3"}, None

        with patch.object(unifi_home, "PAGE_LIMIT", 1):
            outcome, calls = run(
                unifi_home.poll, {"UNIFI_HOME_API_KEY": "key"}, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler,
            )
        device_pages = [url for url in urls(calls) if url.endswith("/devices")]
        self.assertEqual(len(device_pages), count)
        staged = [
            record for record in outcome.records
            if record.dataset == "device" and record.state == "settled"
        ]
        self.assertEqual(
            {record.payload["name"] for record in staged},
            {f"d{index}" for index in range(count)},
        )
        statistics = [
            record for record in outcome.records
            if record.dataset == "device_statistics" and record.state == "settled"
        ]
        self.assertEqual(
            {record.source_record for record in statistics},
            {f"{SITE}:{device_id(index)}" for index in range(count)},
        )
        self.assertTrue(all(record.payload["uptimeSec"] == 1 for record in statistics))

    def test_a_repeated_integration_page_fails_that_list(self):
        """A stuck page is not a second copy of the same devices."""
        device = {"id": DEVICE, "name": "Hall", "state": "online"}

        def handler(method, url, kwargs):
            if url.endswith("/v1/sites"):
                return 200, {"data": [{"id": SITE, "name": "Home"}], "totalCount": 1}, None
            if url.endswith("/devices"):
                return 200, {"data": [device], "totalCount": 9999}, None
            if url.endswith("/clients"):
                return 200, {"data": [], "totalCount": 0}, None
            return 200, {"uptimeSec": 1}, None

        with patch.object(unifi_home, "PAGE_LIMIT", 1):
            outcome, calls = run(
                unifi_home.poll, {"UNIFI_HOME_API_KEY": "key"}, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler,
            )
        self.assertEqual(len([url for url in urls(calls) if url.endswith("/devices")]), 2)
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.error_class, "invalid_response")
        failed = next(record for record in outcome.records if record.dataset == "device")
        self.assertEqual(failed.state, "failed")
        self.assertEqual(failed.error_class, "invalid_response")
        self.assertFalse(any(
            record.dataset == "device" and record.state == "settled" for record in outcome.records
        ))

    def test_classic_mode_isolates_a_dataset_failure_and_drops_the_session(self):
        def handler(method, url, kwargs):
            if url.endswith("/api/login"):
                self.assertEqual(method, "POST")
                return 200, {"meta": {"rc": "ok"}}, {"cookies": {"unifises": "session-secret"}}
            if url.endswith("/logout"):
                return 200, {}, None
            if url.endswith("/stat/health"):
                return 500, {}, None
            if url.endswith("/api/self/sites"):
                return 200, {"meta": {"rc": "ok"}, "data": [{"_id": "site-id", "name": "default", "desc": "Home"}]}, None
            if url.endswith("/rest/account"):
                return 200, {"meta": {"rc": "ok"}, "data": [{"_id": "acct", "name": "wifi", "password": "radius-password-value"}]}, None
            if url.endswith("/rest/radiusprofile"):
                return 200, {"meta": {"rc": "ok"}, "data": [{"_id": "rad", "name": "Default", "x_secret": "radius-shared-secret"}]}, None
            return 200, {"meta": {"rc": "ok"}, "data": [{"_id": "1", "name": "row"}]}, None

        outcome, calls = run(unifi_home.poll, {
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler, target_scope={"site": "default"})
        self.assertTrue(outcome.failed)
        site = next(record for record in outcome.records if record.dataset == "site" and record.state == "settled")
        self.assertEqual(site.source_record, "default")
        self.assertEqual(site.scope, {"site": "default"})
        self.assertFalse(site.empty)
        self.assertTrue(any(record.dataset == "device" and record.state == "settled" for record in outcome.records))
        self.assertTrue(any(record.dataset == "stat_health" and record.state == "failed" for record in outcome.records))
        self.assertTrue(any(url.endswith("/logout") for url in urls(calls)))
        self.assertNotIn("session-secret", json.dumps([record.payload for record in outcome.records if record.payload]))
        self.assertIn("session-secret", outcome.secrets)
        requested = [url.split("?")[0] for url in urls(calls)]
        for tail in (
            "/rest/account", "/rest/hotspotop", "/rest/radiusprofile", "/get/setting", "/self",
        ):
            self.assertTrue(any(url.endswith(f"/api/s/default{tail}") for url in requested), tail)
        for path in unifi_home.CONTROLLER_EXCLUSIONS:
            rendered = path.format(site="default")
            self.assertFalse(any(url.endswith(rendered) for url in requested), path)
        account = next(record for record in outcome.records if record.dataset == "rest_account" and record.state == "settled")
        self.assertEqual(account.payload["password"], "radius-password-value")
        self.assertEqual(account.scope, {"site": "default"})
        profile = next(record for record in outcome.records if record.dataset == "rest_radiusprofile" and record.state == "settled")
        self.assertEqual(profile.payload["x_secret"], "radius-shared-secret")
        for dataset in ("rest_hotspotop", "get_setting", "self"):
            self.assertTrue(any(record.dataset == dataset and record.state == "settled" for record in outcome.records), dataset)
        excluded = {unifi_home._dataset(path) for path in unifi_home.CONTROLLER_EXCLUSIONS}
        self.assertFalse(any(record.dataset in excluded for record in outcome.records))

    def test_an_empty_site_catalog_is_controller_evidence_and_skips_site_reads(self):
        """A fresh controller with ``data: []`` must not look like site was never staged."""
        self.assertEqual(unifi_home.CLASSIC_CONTROLLER_READS[0], unifi_home.DISCOVERY_READ)
        self.assertEqual(unifi_home.EMPTY_MARKERS["site"], "_empty.site")

        def handler(method, url, kwargs):
            if url.endswith("/api/login"):
                return 200, {"meta": {"rc": "ok"}}, {"cookies": {"unifises": "session-secret"}}
            if url.endswith("/logout"):
                return 200, {}, None
            if "/api/s/" in url:
                raise AssertionError(url)
            return 200, {"meta": {"rc": "ok"}, "data": []}, None

        outcome, calls = run(unifi_home.poll, {
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler)
        gets = [url for method, url, _kwargs in calls if method == "GET"]
        self.assertTrue(gets[0].endswith("/api/self/sites"))
        self.assertTrue(any(url.endswith("/api/stat/sites") for url in gets[1:]))
        self.assertFalse(any("/api/s/" in url for url in gets))
        empty = [record for record in outcome.records if record.dataset == "site"]
        self.assertEqual(len(empty), 1)
        self.assertTrue(empty[0].empty)
        self.assertEqual(empty[0].source_record, "controller")
        self.assertIsNone(empty[0].scope)
        self.assertEqual(empty[0].payload, {"data": []})
        self.assertEqual(empty[0].state, "settled")

    def test_controller_confirmed_exclusions_are_recorded_and_not_issued(self):
        """Bare session and extension are 400s. Admin is 403 for the view-only login."""
        self.assertEqual(set(unifi_home.CONTROLLER_EXCLUSIONS), {
            "/api/s/{site}/stat/session",
            "/api/s/{site}/list/extension",
            "/api/stat/admin",
        })
        issued = set(unifi_home.CLASSIC_ENDPOINTS)
        classic = unifi_home.expected_datasets(
            {}, {"UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw"},
        )
        for path, reason in unifi_home.CONTROLLER_EXCLUSIONS.items():
            self.assertNotIn(path, issued)
            self.assertIn("job-dclo61m1egvs73cn1d5g", reason)
            self.assertNotIn(unifi_home._dataset(path), unifi_home.DATASETS)
            self.assertNotIn(unifi_home._dataset(path), classic)
        self.assertIn("400", unifi_home.CONTROLLER_EXCLUSIONS["/api/s/{site}/stat/session"])
        self.assertIn("400", unifi_home.CONTROLLER_EXCLUSIONS["/api/s/{site}/list/extension"])
        self.assertIn("403", unifi_home.CONTROLLER_EXCLUSIONS["/api/stat/admin"])
        self.assertIn("view-only", unifi_home.CONTROLLER_EXCLUSIONS["/api/stat/admin"])

    def test_the_default_label_does_not_drop_the_integration_api_site(self):
        """Live binding is the classic name. The integration API's id is a UUID and its name is the display label."""
        site_id = "88f7af54-98f8-306a-a1c7-c9349722b1f6"

        def handler(method, url, kwargs):
            if url.endswith("/v1/sites"):
                return 200, {"data": [{
                    "id": site_id, "name": "Default", "internalReference": "default",
                }], "totalCount": 1}, None
            if url.endswith("/devices"):
                self.assertIn(site_id, url)
                return 200, {"data": [{"id": DEVICE, "name": "Hall", "state": "online"}], "totalCount": 1}, None
            if url.endswith("/clients"):
                return 200, {"data": [{"id": "44444444-4444-4444-4444-444444444444", "name": "Phone"}], "totalCount": 1}, None
            if url.endswith("/statistics/latest"):
                return 200, {"uptimeSec": 5}, None
            return 200, {"firmwareVersion": "1.2.3", "id": DEVICE, "name": "Hall"}, None

        outcome, calls = run(
            unifi_home.poll, {"UNIFI_HOME_API_KEY": "key"}, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler,
            target_scope={"site": ["default"]},
        )
        self.assertTrue(any(
            record.dataset == "client" and record.payload["name"] == "Phone" and record.scope == {"site": site_id}
            for record in outcome.records
        ))
        self.assertTrue(any(
            record.dataset == "device" and record.scope == {"site": site_id} for record in outcome.records
        ))
        self.assertTrue(any(site_id in url for url in urls(calls)))

    def test_every_site_the_credential_returns_is_fetched(self):
        other = "99999999-9999-9999-9999-999999999999"

        def handler(method, url, kwargs):
            if url.endswith("/v1/sites"):
                return 200, {"data": [{"id": SITE, "name": "Home"}, {"id": other, "name": "Guest"}], "totalCount": 2}, None
            if "/devices" in url or "/clients" in url:
                return 200, {"data": [], "totalCount": 0}, None
            return 200, {"firmwareVersion": "1.2.3"}, None

        outcome, calls = run(
            unifi_home.poll, {"UNIFI_HOME_API_KEY": "key"}, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler,
            target_scope={"site": ["default"]},
        )
        self.assertTrue(any(record.scope == {"site": SITE} for record in outcome.records))
        self.assertTrue(any(record.scope == {"site": other} for record in outcome.records))
        self.assertTrue(any(other in url for url in urls(calls)))

    def test_classic_reads_a_site_that_is_not_named_default(self):
        def handler(method, url, kwargs):
            if url.endswith("/api/login"):
                return 200, {"meta": {"rc": "ok"}}, {"cookies": {"unifises": "session-secret"}}
            if url.endswith("/logout"):
                return 200, {}, None
            if url.endswith("/stat/device"):
                return 500, {}, None
            if url.endswith("/api/self/sites") or url.endswith("/api/stat/sites"):
                return 200, {"meta": {"rc": "ok"}, "data": [{"name": "hq", "desc": "Home"}]}, None
            return 200, {"meta": {"rc": "ok"}, "data": [{"_id": "1", "name": "phone"}]}, None

        outcome, calls = run(unifi_home.poll, {
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler, target_scope={"site": ["default"]})
        self.assertTrue(any("/api/s/hq/stat/sta" in url for url in urls(calls)))
        self.assertTrue(any(
            record.dataset == "device" and record.state == "failed" and record.scope == {"site": "hq"}
            for record in outcome.records
        ))
        self.assertTrue(any(
            record.dataset == "client" and record.state == "settled" and record.scope == {"site": "hq"}
            for record in outcome.records
        ))
        self.assertTrue(any(record.dataset == "stat_health" and record.state == "settled" for record in outcome.records))
        self.assertTrue(any(record.dataset == "stat_sites" and record.scope == {"site": "hq"} for record in outcome.records))

    def test_an_api_key_does_not_suppress_classic_reads(self):
        def handler(method, url, kwargs):
            if url.endswith("/api/login"):
                return 401, {}, None
            if url.endswith("/v1/sites"):
                return 200, {"data": [{"id": SITE, "name": "Default", "internalReference": "default"}], "totalCount": 1}, None
            if url.endswith("/devices"):
                return 200, {"data": [{"id": DEVICE, "name": "Hall", "state": "offline"}], "totalCount": 1}, None
            if url.endswith("/clients"):
                return 200, {"data": [{"id": "44444444-4444-4444-4444-444444444444", "name": "Phone"}], "totalCount": 1}, None
            return 200, {"firmwareVersion": "1.2.3"}, None

        outcome, calls = run(unifi_home.poll, {
            "UNIFI_HOME_API_KEY": "key", "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler, target_scope={"site": ["default"]})
        self.assertTrue(any(record.dataset == "client" and record.payload["name"] == "Phone" for record in outcome.records))
        self.assertTrue(any(url.endswith("/api/login") for url in urls(calls)))
        self.assertTrue(outcome.failed)

    def test_http_and_disabled_verification_are_refused(self):
        def handler(method, url, kwargs):
            raise AssertionError("insecure target was dialed")

        for document in (
            {"UNIFI_HOME_URL": "http://unifi.example.test"},
            {"UNIFI_HOME_URL": "https://unifi.example.test", "UNIFI_HOME_VERIFY_TLS": "false"},
        ):
            with self.assertRaises(PollError) as caught:
                run(unifi_home.poll, {"UNIFI_HOME_API_KEY": "key"}, document, handler, target_scope={"site": SITE})
            self.assertEqual(caught.exception.error_class, "insecure_target")

    def test_a_controller_without_a_site_binding_is_still_read(self):
        def handler(method, url, kwargs):
            if url.endswith("/v1/sites"):
                return 200, {"data": [{"id": SITE, "name": "Home"}], "totalCount": 1}, None
            if "/devices" in url or "/clients" in url:
                return 200, {"data": [], "totalCount": 0}, None
            return 200, {"firmwareVersion": "1.2.3"}, None

        outcome, calls = run(
            unifi_home.poll, {"UNIFI_HOME_API_KEY": "key"}, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler,
        )
        self.assertTrue(calls)
        self.assertTrue(any(record.dataset == "site" and record.scope == {"site": SITE} for record in outcome.records))

    def test_missing_credentials_are_not_read(self):
        def handler(method, url, kwargs):
            raise AssertionError("unconfigured controller was dialed")

        with self.assertRaises(NotConfigured):
            run(unifi_home.poll, {}, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler)

    def test_typed_dpi_and_report_reads_stage_the_detail(self):
        """POST by_app and the report series. Client reports and other reads stay GET."""
        from apps.commondata.tests.unifi_typed_fixtures import (
            DPI_PROMISED, DPI_RESPONSE, REPORT_PERIODS, REPORT_PROMISED, REPORT_SERIES_SCOPES,
            SITEDPI_RESPONSE, report_response,
        )
        from apps.moab.read_models.exposure import withholds_empty_object

        def handler(method, url, kwargs):
            if url.endswith("/api/login"):
                self.assertEqual(method, "POST")
                return 200, {"meta": {"rc": "ok"}}, {"cookies": {"unifises": "session-secret"}}
            if url.endswith("/logout"):
                return 200, {}, None
            if url.endswith("/api/self/sites"):
                return 200, {"meta": {"rc": "ok"}, "data": [{"name": "default", "desc": "Home"}]}, None
            if url.endswith("/stat/dpi"):
                self.assertEqual(method, "POST")
                self.assertEqual(kwargs["json"], {"type": "by_app"})
                return 200, DPI_RESPONSE, None
            if url.endswith("/stat/sitedpi"):
                self.assertEqual(method, "POST")
                self.assertEqual(kwargs["json"], {"type": "by_app"})
                return 200, SITEDPI_RESPONSE, None
            for period in REPORT_PERIODS:
                for scope in (*REPORT_SERIES_SCOPES, "user"):
                    if not url.endswith(f"/stat/report/{period}.{scope}"):
                        continue
                    if scope == "user":
                        self.assertEqual(method, "GET")
                        self.assertNotIn("json", kwargs)
                        return 200, {"meta": {"rc": "ok"}, "data": []}, None
                    self.assertEqual(method, "POST")
                    body = kwargs["json"]
                    self.assertEqual(body["attrs"], ["time", "bytes", "tx_bytes", "rx_bytes"])
                    end = int(NOW.timestamp() * 1000)
                    if period in unifi_home.REPORT_HOUR_ALIGNED:
                        end -= end % unifi_home._HOUR_MS
                    self.assertEqual(body["end"], end)
                    self.assertEqual(body["start"], end - unifi_home.REPORT_SPAN_MS[period])
                    return 200, report_response(scope), None
            if url.endswith("/stat/report/archive.speedtest"):
                self.assertEqual(method, "GET")
                return 200, {"meta": {"rc": "ok"}, "data": []}, None
            self.assertEqual(method, "GET")
            return 200, {"meta": {"rc": "ok"}, "data": [{"_id": "1", "name": "row"}]}, None

        outcome, calls = run(unifi_home.poll, {
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler)
        dpi = [record for record in outcome.records if record.dataset == "stat_dpi" and not record.empty]
        sitedpi = [record for record in outcome.records if record.dataset == "stat_sitedpi" and not record.empty]
        self.assertEqual(len(dpi), 1)
        self.assertEqual(len(sitedpi), 2)
        self.assertEqual(dpi[0].payload["mac"], "aa:bb:cc:dd:ee:ff")
        for record in dpi + sitedpi:
            self.assertFalse(withholds_empty_object(record.payload))
            self.assertTrue(set(DPI_PROMISED) <= set(record.payload))
            self.assertNotEqual(record.payload, {})
        for period in REPORT_PERIODS:
            for scope in REPORT_SERIES_SCOPES:
                dataset = f"stat_report_{period}.{scope}"
                rows = [record for record in outcome.records if record.dataset == dataset and not record.empty]
                self.assertEqual(len(rows), 1, dataset)
                self.assertTrue(set(REPORT_PROMISED) <= set(rows[0].payload), dataset)
                self.assertNotEqual(set(rows[0].payload), {"o", "oid", "site"})
        posted = [url for method, url, _kwargs in calls if method == "POST" and "/stat/" in url]
        self.assertEqual(len(posted), 14)
        self.assertTrue(any(url.endswith("/stat/report/hourly.user") for url in urls(calls)))

    def test_an_empty_dpi_object_is_not_staged_as_detail(self):
        """A controller that still answers ``{}`` does not settle a detail row."""
        from apps.moab.read_models.exposure import withholds_empty_object

        def handler(method, url, kwargs):
            if url.endswith("/api/login"):
                return 200, {"meta": {"rc": "ok"}}, {"cookies": {"unifises": "session-secret"}}
            if url.endswith("/logout"):
                return 200, {}, None
            if url.endswith("/api/self/sites"):
                return 200, {"meta": {"rc": "ok"}, "data": [{"name": "default"}]}, None
            if url.endswith("/stat/dpi") or url.endswith("/stat/sitedpi"):
                self.assertEqual(method, "POST")
                self.assertEqual(kwargs["json"], {"type": "by_app"})
                return 200, {"meta": {"rc": "ok"}, "data": {}}, None
            return 200, {"meta": {"rc": "ok"}, "data": []}, None

        outcome, _calls = run(unifi_home.poll, {
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler)
        self.assertTrue(withholds_empty_object({}))
        for dataset in ("stat_dpi", "stat_sitedpi"):
            rows = [record for record in outcome.records if record.dataset == dataset]
            self.assertEqual(len(rows), 1, dataset)
            self.assertTrue(rows[0].empty, dataset)
            self.assertEqual(rows[0].payload, {"data": []})
            self.assertNotEqual(rows[0].payload, {})


class _Page:
    def __init__(self, status=200, body=b"<html></html>", location=None, encoding=None, fail=None):
        self.status, self.body, self.location, self.encoding, self.fail = status, body, location, encoding, fail

    def request(self, method, path, headers=None):
        if self.fail == "request":
            raise self.fail_error

    def getresponse(self):
        if self.fail == "response":
            raise self.fail_error
        page = self

        class Response:
            status = page.status

            def read(self):
                return page.body

            def getheaders(self):
                return [("X-Test", "first"), ("X-Test", "second")]

            def getheader(self, name):
                if name == "Location":
                    return page.location
                if name == "Content-Encoding":
                    return page.encoding
                return None

        return Response()

    fail_error = TimeoutError("timed out")


class _Socket:
    def __init__(self, cert):
        self._cert = cert
        self.timeouts = []

    def getpeercert(self, binary_form=False):
        return b"certificate DER" if binary_form else self._cert

    def settimeout(self, timeout):
        self.timeouts.append(timeout)


class _Conn:
    def __init__(self, page, cert):
        self.sock = _Socket(cert)
        self.page = page
        self.closed = False

    def request(self, method, path, headers=None):
        self.page.request(method, path, headers)

    def getresponse(self):
        return self.page.getresponse()

    def close(self):
        self.closed = True


class WebsitesTests(SimpleTestCase):
    def _cert(self):
        return {"notAfter": "Dec 31 23:59:59 2027 GMT"}

    def _poll(self, open_host):
        with (
            patch.object(websites, "SITES", websites.SITES[:1]),
            patch.object(websites.RealProber, "dns", return_value={"state": "up", "latency_ms": 1, "detail": "resolves"}),
            patch.object(websites, "_open", open_host),
            patch("requests.get", side_effect=AssertionError("the website probe must not use requests")),
        ):
            return run(websites.poll, {}, {}, lambda *args: None)

    def test_a_handshake_timeout_is_unknown_and_a_refusal_is_still_down(self):
        for error, expected, failing_level, tls_state in (
            (TimeoutError("timed out"), "unknown", None, "unknown"),
            (ConnectionRefusedError("refused"), "down", "tls", "down"),
        ):
            opened = []

            def open_host(host, error=error):
                opened.append(host)
                raise error

            with self.subTest(error=type(error).__name__):
                outcome, _ = self._poll(open_host)
                records = {record.dataset: record for record in outcome.records}
                self.assertFalse(outcome.failed)
                self.assertEqual(opened, ["junglestem.com", "junglestem.com"])
                self.assertEqual(records["tls"].payload["state"], tls_state)
                self.assertEqual(records["http"].payload["state"], "unknown")
                self.assertEqual(records["verdict"].payload["state"], expected)
                self.assertEqual(records["verdict"].payload["failing_level"], failing_level)

    def test_shared_connect_timeouts_only_classify_with_a_healthy_other_address(self):
        hosts = ("first.example", "second.example", "control.example")
        sites = tuple((host, host, f"https://{host}") for host in hosts)
        for scenario, expected in (
            ("shared timeout", "egress_blocked"),
            ("no healthy control", "unknown"),
            ("peer answers", "unknown"),
            ("peer recovers", "unknown"),
            ("short timeout", "unknown"),
        ):
            with self.subTest(scenario=scenario):
                clock = [0]
                connections = []

                def resolve(host, *args, **kwargs):
                    address = "192.0.2.2" if host == hosts[2] else "192.0.2.1"
                    return [(2, 1, 6, "", (address, 443))]

                def open_host(host):
                    connections.append(host)
                    if (
                        (host == hosts[2] and scenario != "no healthy control")
                        or (host == hosts[1] and scenario == "peer answers")
                        or (host == hosts[1] and scenario == "peer recovers" and connections.count(host) == 2)
                    ):
                        return _Conn(_Page(), self._cert())
                    clock[0] += 1 if scenario == "short timeout" else websites.CONNECT_TIMEOUT
                    raise TimeoutError("timed out")

                with (
                    patch.object(websites, "SITES", sites),
                    patch.object(websites.socket, "getaddrinfo", side_effect=resolve),
                    patch.object(websites, "_open", side_effect=open_host),
                    patch.object(websites.time, "monotonic", side_effect=lambda: clock[0]),
                ):
                    outcome, _ = run(websites.poll, {}, {}, lambda *args: None)
                records = {(record.source_record, record.dataset): record.payload for record in outcome.records}
                verdict = records[hosts[0], "verdict"]
                self.assertEqual(verdict["state"], expected)
                self.assertEqual(verdict["initial_attempt"]["state"], "unknown")
                self.assertEqual(verdict["levels"]["http"], "unknown")
                self.assertEqual(records[hosts[0], "http"]["state"], "unknown")
                if expected == "egress_blocked":
                    self.assertIn("192.0.2.1", verdict["detail"])
                    self.assertEqual(records[hosts[1], "verdict"]["state"], expected)
                    self.assertEqual(records[hosts[2], "verdict"]["state"], "up")

    def test_a_reset_after_the_handshake_is_down_at_http_and_the_certificate_stands(self):
        page = _Page(fail="response")
        page.fail_error = ConnectionResetError("reset")
        opened = []

        def open_host(host):
            conn = _Conn(page, self._cert())
            opened.append(conn)
            return conn

        outcome, _ = self._poll(open_host)
        records = {record.dataset: record for record in outcome.records}
        self.assertEqual(len(opened), 2)
        self.assertTrue(all(conn.closed for conn in opened))
        self.assertEqual(records["tls"].payload["state"], "up")
        self.assertIn("cert_days_left", records["tls"].payload)
        self.assertEqual(records["http"].payload["state"], "down")
        self.assertEqual(records["verdict"].payload["state"], "down")
        self.assertEqual(records["verdict"].payload["failing_level"], "http")

    def test_a_healthy_page_is_one_closed_connection_and_a_read_timeout_stays_unknown(self):
        for fail, expected, attempts in (
            (None, "up", 1),
            ("request", "unknown", 2),
        ):
            opened = []

            def open_host(host, fail=fail):
                conn = _Conn(_Page(fail=fail), self._cert())
                opened.append(conn)
                return conn

            with self.subTest(fail=fail):
                outcome, _ = self._poll(open_host)
                records = {record.dataset: record for record in outcome.records}
                self.assertEqual(len(opened), attempts)
                self.assertTrue(all(conn.closed for conn in opened))
                self.assertEqual(records["verdict"].payload["state"], expected)
                if fail is None:
                    self.assertEqual(records["http"].payload["status_code"], 200)
                    self.assertEqual(records["app"].payload["state"], "up")
                    self.assertEqual(records["tls"].payload["state"], "up")
                    self.assertEqual(opened[0].sock.timeouts, [websites.READ_TIMEOUT])

    def test_the_live_client_is_a_fresh_stdlib_connection_with_no_proxy_context(self):
        seen = []

        class Connection:
            def __init__(self, host, port, timeout=None, context=None):
                self.host, self.port, self.timeout, self.context = host, port, timeout, context
                self.sock = _Socket({"notAfter": "Dec 31 23:59:59 2027 GMT"})
                self.closed = False
                seen.append(self)

            def connect(self):
                return None

            def request(self, method, path, headers=None):
                self.method, self.path, self.headers = method, path, headers

            def getresponse(self):
                return _Page().getresponse()

            def close(self):
                self.closed = True

        with (
            patch.object(websites.http.client, "HTTPSConnection", Connection),
            patch("requests.get", side_effect=AssertionError("the website probe must not use requests")),
        ):
            tls, http, app = websites.RealProber().observe("junglestem.com", "https://junglestem.com/path")
            websites.RealProber().observe("junglestem.com", "https://junglestem.com/path")
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(conn.closed for conn in seen))
        self.assertEqual(seen[0].host, "junglestem.com")
        self.assertEqual((seen[0].port, seen[0].timeout), (443, websites.CONNECT_TIMEOUT))
        self.assertIsInstance(seen[0].context, ssl.SSLContext)
        self.assertFalse(seen[0].context.post_handshake_auth)
        self.assertEqual(seen[0].method, "GET")
        self.assertEqual(seen[0].path, "/path")
        self.assertEqual(seen[0].headers["Connection"], "close")
        self.assertEqual(tls.state, "up")
        self.assertEqual(http.state, "up")
        self.assertEqual(app.state, "up")

    def test_an_https_redirect_is_followed_on_a_new_connection(self):
        pages = [
            _Page(status=301, body=b"moved", location="https://www.example.test/home"),
            _Page(status=200, body=b"<html>ok</html>"),
        ]
        opened = []

        def open_host(host):
            conn = _Conn(pages[len(opened)], self._cert())
            opened.append((host, conn))
            return conn

        outcome, _ = self._poll(open_host)
        records = {record.dataset: record for record in outcome.records}
        self.assertEqual([host for host, _ in opened], ["junglestem.com", "www.example.test"])
        self.assertTrue(all(conn.closed for _, conn in opened))
        self.assertEqual(records["http"].payload["status_code"], 200)
        self.assertEqual(records["app"].payload["state"], "up")
        self.assertEqual(records["verdict"].payload["state"], "up")
        self.assertEqual(records["tls"].payload["state"], "up")

    def test_widened_evidence_survives_a_retry_and_redirect(self):
        body = b"<html>" + bytes(range(256)) * 32
        pages = iter([
            _Page(fail="response"),
            _Page(status=302, body=b"redirect", location="/page"),
            _Page(body=body),
        ])
        addresses = [
            (2, 1, 6, "", ("192.0.2.1", 443)),
            (10, 1, 6, "", ("2001:db8::1", 443, 0, 3)),
        ]
        with (
            patch.object(websites, "SITES", websites.SITES[:1]),
            patch.object(websites.socket, "getaddrinfo", return_value=addresses),
            patch.object(websites, "_open", side_effect=lambda host: _Conn(next(pages), self._cert())),
        ):
            outcome, _ = run(websites.poll, {}, {}, lambda *args: None)
        records = {record.dataset: record.payload for record in outcome.records}
        self.assertEqual(records["dns"]["addresses"][1]["socket_address"], ["2001:db8::1", 443, 0, 3])
        self.assertEqual(records["tls"]["peer_certificates"][0]["certificate"], self._cert())
        self.assertEqual(base64.b64decode(records["tls"]["peer_certificates"][0]["der_base64"]), b"certificate DER")
        responses = records["http"]["responses"]
        self.assertEqual([response["status_code"] for response in responses], [302, 200])
        self.assertEqual(responses[1]["headers"], [
            {"name": "X-Test", "value": "first"}, {"name": "X-Test", "value": "second"},
        ])
        self.assertEqual(base64.b64decode(responses[0]["body_base64"]), b"redirect")
        self.assertEqual(base64.b64decode(responses[1]["body_base64"]), body)
        self.assertEqual(records["http"]["initial_attempt"]["state"], "unknown")
        self.assertEqual(records["verdict"]["state"], "up")

    def test_retries_a_down_level_once_and_stages_both_observations(self):
        calls = []

        class Prober:
            def dns(self, host):
                calls.append(("dns", host))
                return {"state": "down", "latency_ms": 3, "detail": "does not resolve"}

            def tls(self, host):
                raise AssertionError("dns down does not continue")

            def http(self, url):
                raise AssertionError("dns down does not continue")

        outcome, _calls = run(websites.poll, {}, {}, lambda *args: None, prober=Prober())
        self.assertEqual(calls.count(("dns", "junglestem.com")), 2)
        verdict = next(record for record in outcome.records if record.dataset == "verdict" and record.source_record == "junglestem-com")
        self.assertEqual(verdict.payload["state"], "down")
        self.assertTrue(all(record.state == "settled" for record in outcome.records))

    def test_a_connect_timeout_is_retried_after_the_other_sites_and_that_attempt_is_staged(self):
        """The successful retry is current and the timeout stays in its evidence."""
        order = []
        timed_out = (
            {"state": "unknown", "latency_ms": websites.CONNECT_TIMEOUT * 1000, "detail": "TLS probe timed out (TimeoutError)"},
            {"state": "unknown", "latency_ms": websites.CONNECT_TIMEOUT * 1000, "detail": "HTTP probe timed out (TimeoutError)"},
            {"state": "unknown", "latency_ms": None, "detail": "not reached"},
        )
        answered = (
            {"state": "up", "latency_ms": 40, "detail": "certificate valid for 70 more days", "cert_days_left": 70},
            {"state": "up", "latency_ms": 180, "detail": "status 200", "status_code": 200},
            {"state": "up", "latency_ms": None, "detail": "HTML page returned", "content_length": 12},
        )

        class Prober:
            def dns(self, host):
                order.append(("dns", host))
                return {"state": "up", "latency_ms": 4, "detail": "resolves to 1 address(es)"}

            def observe(self, host, url):
                order.append(("observe", host))
                if host == "junglestem.com" and order.count(("observe", host)) == 1:
                    return timed_out
                return answered

        outcome, _calls = run(websites.poll, {}, {}, lambda *args: None, prober=Prober())
        hosts = [host for kind, host in order if kind == "observe"]
        first_pass = hosts[:len(websites.SITES)]
        self.assertEqual([host for _slug, host, _url in websites.SITES], first_pass)
        self.assertEqual(hosts[len(websites.SITES):], ["junglestem.com"])
        self.assertLess(hosts.index("prism.jstem.io"), hosts.index("junglestem.com", 1))
        verdict = next(record for record in outcome.records if record.dataset == "verdict" and record.source_record == "junglestem-com")
        http = next(record for record in outcome.records if record.dataset == "http" and record.source_record == "junglestem-com")
        tls = next(record for record in outcome.records if record.dataset == "tls" and record.source_record == "junglestem-com")
        self.assertEqual(verdict.payload["state"], "up")
        self.assertEqual(http.payload["state"], "up")
        self.assertEqual(http.payload["latency_ms"], 180)
        self.assertEqual(http.payload["detail"], "status 200")
        self.assertNotIn("timed out", tls.payload["detail"])
        self.assertEqual(tls.payload["initial_attempt"], timed_out[0])
        self.assertTrue(all(record.state == "settled" for record in outcome.records))

    def test_a_stored_list_is_what_this_cycle_probes(self):
        calls = []

        class Prober:
            def dns(self, host):
                calls.append(host)
                return {"state": "up", "latency_ms": 1, "detail": "resolves"}

            def observe(self, host, url):
                return (
                    {"state": "up", "latency_ms": 4, "detail": "certificate valid", "cert_days_left": 70},
                    {"state": "up", "latency_ms": 12, "detail": "status 200", "status_code": 200},
                    {"state": "up", "latency_ms": None, "detail": "HTML page returned", "content_length": 8},
                )

        stored = {"sites": [{
            "slug": "example-shop-test", "name": "Example Shop",
            "host": "example-shop.test", "url": "https://example-shop.test/home",
        }]}
        with patch.object(websites, "SITES", (("should-not-run", "should-not.example", "https://should-not.example"),)):
            outcome, _calls = run(websites.poll, {}, stored, lambda *args: None, prober=Prober())
        self.assertEqual(calls, ["example-shop.test"])
        http = next(record for record in outcome.records if record.dataset == "http")
        self.assertEqual(http.source_record, "example-shop-test")
        self.assertEqual({record.source_record for record in outcome.records}, {"example-shop-test"})
        self.assertTrue(all(
            record.prune_before == NOW - timedelta(days=websites.RETENTION_DAYS) for record in outcome.records
        ))
        self.assertEqual(outcome.prune_datasets, frozenset(websites.DATASETS))
        self.assertEqual(outcome.prune_before, NOW - timedelta(days=websites.RETENTION_DAYS))
        self.assertFalse(outcome.failed)

    def test_an_empty_stored_list_probes_nothing(self):
        class Prober:
            def dns(self, host):
                raise AssertionError(host)

        outcome, _calls = run(websites.poll, {}, {"sites": []}, lambda *args: None, prober=Prober())
        self.assertEqual(outcome.records, [])
        self.assertEqual(outcome.prune_datasets, frozenset(websites.DATASETS))
        self.assertEqual(outcome.prune_before, NOW - timedelta(days=websites.RETENTION_DAYS))
        self.assertFalse(outcome.failed)

    def test_a_stored_list_that_is_not_a_list_fails_the_cycle(self):
        with self.assertRaises(SiteError):
            run(websites.poll, {}, {"sites": "nope"}, lambda *args: None)


class GrafanaTests(SimpleTestCase):
    def test_the_catalog_is_the_nine_grafana_datasets(self):
        emitted, unresolved = emitted_datasets(grafana)
        self.assertEqual(unresolved, [])
        self.assertEqual(emitted, set(grafana.DATASETS))
        self.assertEqual(grafana.expected_datasets(
            {"GRAFANA_URL": "https://grafana.example.test"}, {"GRAFANA_READ_TOKEN": "token"},
        ), [
            grafana.FOLDERS_DATASET, grafana.SILENCES_DATASET, grafana.ALERTS_DATASET,
            grafana.ANNOTATIONS_DATASET, grafana.DASHBOARDS_DATASET, grafana.DASHBOARD_DATASET,
            grafana.RULES_DATASET, grafana.STATES_DATASET, grafana.HISTORY_DATASET,
        ])
        self.assertEqual(grafana.expected_datasets(
            {"INFLUX_URL": "https://influx.example.test", "INFLUX_ORG": "org", "INFLUX_PRISM_BUCKET": "bucket"},
            {"INFLUX_PRISM_READ_TOKEN": "token"},
        ), [])

    def test_influx_credentials_do_not_poll(self):
        def handler(method, url, kwargs):
            raise AssertionError(url)

        with self.assertRaises(NotConfigured):
            run(grafana.poll, {"INFLUX_PRISM_READ_TOKEN": "influx"}, {
                "INFLUX_URL": "https://influx.example.test", "INFLUX_ORG": "org",
                "INFLUX_PRISM_BUCKET": "stemcell-moab-prism",
            }, handler)

    def test_annotation_pages_stop_at_the_retention_cutoff(self):
        window_from = int(NOW.replace(year=2025).timestamp() * 1000)
        window_to = int(NOW.timestamp() * 1000)
        page_size = grafana.ANNOTATION_LIMIT
        history = [
            {"id": offset, "time": window_from + offset}
            for offset in range(2 * page_size - 1, -page_size - 1, -1)
        ]
        windows = []

        def handler(method, url, kwargs):
            path = self._path(url)
            if path == grafana.ANNOTATIONS_PATH:
                params = kwargs["params"]
                windows.append((params["from"], params["to"]))
                if params["to"] < window_from:
                    return 500, {}, None
                return 200, [
                    item for item in history if params["from"] <= item["time"] <= params["to"]
                ][:params["limit"]], None
            if path == grafana.RULER_PATH:
                return 200, {}, None
            if path == grafana.STATES_PATH:
                return 200, {"data": {"groups": []}}, None
            return 200, [], None

        outcome, _calls = run(grafana.poll, {"GRAFANA_READ_TOKEN": "grafana"}, {
            "GRAFANA_URL": "https://grafana.example.test",
        }, handler)
        self.assertEqual(windows, [(window_from, window_to), (window_from, window_from + page_size - 1)])
        self.assertFalse(outcome.failed, outcome.error_class)
        self.assertEqual(
            [(record.payload["id"], record.state) for record in outcome.records
             if record.dataset == grafana.ANNOTATIONS_DATASET],
            [(item["id"], "settled") for item in history[:2 * page_size]],
        )

    def test_stages_every_folder_rule_silence_dashboard_and_annotation(self):
        """Previously withheld rows land: unbound folders, every rule, silences, dashboards, annotations."""
        folders = [
            {"uid": "folder-home", "title": "Americus Airport", "id": 7},
            {"uid": "folder-away", "title": "Away Airport"},
            {"uid": "G9n53gO4z", "title": "GrafanaCloud"},
            {"uid": "-L-tI0O4z", "title": "PRISM Dashboards"},
        ]
        ruler = {
            "Americus Airport": [{"name": "PRISM Alerts", "rules": [
                {"grafana_alert": {"uid": "rule-1", "namespace_uid": "folder-home", "title": "LOC Offline"}},
            ]}],
            "Away Airport": [{"name": "PRISM Alerts", "rules": [
                {"grafana_alert": {"uid": "rule-away", "namespace_uid": "folder-away"}},
            ]}],
        }
        states = {"data": {"groups": [
            {"name": "PRISM Alerts", "file": "Americus Airport", "rules": [
                {"uid": "rule-1", "name": "LOC Offline", "state": "firing"},
            ]},
            {"name": "PRISM Alerts", "file": "Away Airport", "rules": [
                {"uid": "rule-away", "state": "pending"},
            ]},
        ]}}

        def handler(method, url, kwargs):
            path = self._path(url)
            if path == grafana.FOLDERS_PATH:
                return 200, folders, None
            if path == grafana.SILENCES_PATH:
                return 200, [{
                    "id": "sil-1", "status": {"state": "active"}, "comment": "night", "createdBy": "ops",
                    "startsAt": "2026-12-16T00:00:00Z", "endsAt": "2026-12-17T00:00:00Z",
                    "matchers": [{"name": "airport", "value": "Americus Airport"}],
                }], None
            if path == grafana.ALERTS_PATH:
                return 200, [{
                    "fingerprint": "fp-1", "status": {"state": "active"},
                    "startsAt": "2026-12-16T00:00:00Z", "endsAt": "2026-12-16T01:00:00Z",
                    "labels": {"airport": "Americus Airport"},
                }], None
            if path == grafana.SEARCH_PATH:
                return 200, [{
                    "uid": "dash-1", "title": "Americus", "folderTitle": "Americus Airport",
                    "folderUid": "folder-home", "url": "/d/dash-1", "type": "dash-db",
                }], None
            if path == grafana.ANNOTATIONS_PATH:
                return 200, [{
                    "id": 9, "dashboardUID": "dash-1", "text": "note", "tags": ["aid"], "time": 1700000000000,
                }], None
            if path == grafana.RULER_PATH:
                return 200, ruler, None
            if path == grafana.STATES_PATH:
                return 200, states, None
            if path == grafana.HISTORY_PATH:
                self.assertEqual(kwargs["params"]["from"], int(NOW.replace(year=2025).timestamp()))
                return 200, {"data": {"values": []}}, None
            if path == grafana.DASHBOARD_PATH + "dash-1":
                return 200, {
                    "meta": {"folderUid": "folder-home", "folderTitle": "Americus Airport"},
                    "dashboard": {"uid": "dash-1", "title": "Americus", "version": 3},
                }, None
            raise AssertionError(path)

        for scope in ({}, {"project": ["Home/PRISM Alerts"]}):
            outcome, calls = run(grafana.poll, {"GRAFANA_READ_TOKEN": "grafana"}, {
                "GRAFANA_URL": "https://grafana.example.test",
            }, handler, target_scope=scope)
            self.assertFalse(outcome.failed, outcome.error_class)
            self.assertTrue(all(record.scope is None for record in outcome.records))
            self.assertFalse(any("/api/v2/query" in url for _, url, _ in calls))
            self.assertEqual(
                {record.dataset for record in outcome.records if record.state == "settled"},
                set(grafana.DATASETS),
            )
            paths = [self._path(url) for _, url, _ in calls]
            self.assertLess(paths.index(grafana.SEARCH_PATH), paths.index(grafana.DASHBOARD_PATH + "dash-1"))
            rules = next(record for record in outcome.records if record.dataset == "grafana_rules")
            airports = {
                rule["grafana_alert"]["uid"]: rule["grafana_alert"]["airport"]
                for groups in rules.payload.values() for group in groups for rule in group["rules"]
            }
            self.assertEqual(airports, {"rule-1": "Americus Airport", "rule-away": "Away Airport"})
            silence = next(record for record in outcome.records if record.dataset == "grafana_silences")
            self.assertEqual(silence.payload["airport"], "Americus Airport")
            self.assertEqual(silence.payload["status"], "active")
            cloud = next(record for record in outcome.records if record.source_record == "G9n53gO4z")
            self.assertEqual(cloud.payload["title"], "GrafanaCloud")
            boards = next(record for record in outcome.records if record.source_record == "-L-tI0O4z")
            self.assertEqual(boards.payload["title"], "PRISM Dashboards")
            listed = next(record for record in outcome.records if record.dataset == "grafana_dashboards")
            self.assertEqual(listed.payload["url"], "/d/dash-1")
            body = next(record for record in outcome.records if record.dataset == "grafana_dashboard")
            self.assertEqual(body.payload["version"], 3)
            self.assertEqual(body.payload["airport"], "Americus Airport")
            note = next(record for record in outcome.records if record.dataset == "grafana_annotations")
            self.assertEqual(note.payload["text"], "note")
            self.assertEqual(note.payload["airport"], "Americus Airport")
            firing = next(record for record in outcome.records if record.dataset == "grafana_alerts")
            self.assertEqual(firing.payload["airport"], "Americus Airport")
            self._assert_wide_rows_are_readable(outcome)

    def test_alertmanager_folder_label_is_the_folder_title(self):
        """Reserved grafana_folder is the folder title, not a UID.

        Grafana documents alertname and grafana_folder as the reserved labels.
        The deployment's Rome Airport folder holds the KRMG localizer rule (#239).
        """
        def handler(method, url, kwargs):
            path = self._path(url)
            if path == grafana.FOLDERS_PATH:
                return 200, [{"uid": "rome-uid", "title": "Rome Airport"}], None
            if path == grafana.ALERTS_PATH:
                return 200, [{
                    "fingerprint": "krmg-fp",
                    "status": {"state": "active"},
                    "startsAt": "2026-12-20T17:08:00Z",
                    "endsAt": "0001-01-01T00:00:00Z",
                    "labels": {"alertname": "KRMG localizer", "grafana_folder": "Rome Airport"},
                }], None
            if path == grafana.RULER_PATH:
                return 200, {}, None
            if path == grafana.STATES_PATH:
                return 200, {"data": {"groups": []}}, None
            if path in (grafana.SILENCES_PATH, grafana.SEARCH_PATH, grafana.ANNOTATIONS_PATH):
                return 200, [], None
            raise AssertionError(path)

        outcome, _calls = run(grafana.poll, {"GRAFANA_READ_TOKEN": "grafana"}, {
            "GRAFANA_URL": "https://grafana.example.test",
        }, handler)
        self.assertFalse(outcome.failed, outcome.error_class)
        firing = next(record for record in outcome.records if record.dataset == "grafana_alerts")
        self.assertEqual(firing.payload["labels"], {
            "alertname": "KRMG localizer", "grafana_folder": "Rome Airport",
        })
        self.assertEqual(firing.payload["airport"], "Rome Airport")
        row = self._read("alert_instance", {
            "grafana_alerts": [(firing.source_record, NOW, NOW, firing.payload)],
        }).rows[0]
        self.assertEqual(row["airport"], "Rome Airport")
        self.assertEqual(row["fingerprint"], "krmg-fp")

    def test_ruler_forbidden_falls_back_to_every_provisioned_rule(self):
        folders = [
            {"uid": "folder-home", "title": "Home"},
            {"uid": "Home", "title": "Decoy"},
            {"uid": "folder-away", "title": "Away"},
        ]
        provisioning = [
            {"uid": "rule-home", "folderUID": "folder-home", "title": "Home rule", "ruleGroup": "PRISM Alerts"},
            {"uid": "rule-decoy", "folderUID": "Home", "title": "Decoy rule", "ruleGroup": "PRISM Alerts"},
            {"uid": "rule-away", "folderUID": "folder-away", "title": "Away rule", "ruleGroup": "PRISM Alerts"},
        ]
        for status in (403, 404):
            def handler(method, url, kwargs, status=status):
                path = self._path(url)
                if path == grafana.FOLDERS_PATH:
                    return 200, folders, None
                if path == grafana.RULER_PATH:
                    return status, {}, None
                if path == grafana.PROVISIONING_PATH:
                    return 200, provisioning, None
                if path == grafana.STATES_PATH:
                    return 200, {"data": {"groups": []}}, None
                if path == grafana.HISTORY_PATH:
                    return 200, {"data": {"values": []}}, None
                if path in (grafana.SILENCES_PATH, grafana.ALERTS_PATH, grafana.SEARCH_PATH, grafana.ANNOTATIONS_PATH):
                    return 200, [], None
                raise AssertionError(path)

            outcome, calls = run(grafana.poll, {"GRAFANA_READ_TOKEN": "grafana"}, {
                "GRAFANA_URL": "https://grafana.example.test",
            }, handler)
            self.assertFalse(outcome.failed, (status, outcome.error_class))
            rules = next(record for record in outcome.records if record.dataset == "grafana_rules")
            self.assertEqual(rules.source_record, "provisioning")
            self.assertEqual({item["uid"] for item in rules.payload}, {"rule-home", "rule-decoy", "rule-away"})
            self.assertEqual(
                {item["uid"]: item["airport"] for item in rules.payload},
                {"rule-home": "Home", "rule-decoy": "Decoy", "rule-away": "Away"},
            )
            self.assertTrue(all(record.scope is None for record in outcome.records))
            self.assertTrue(any(self._path(url) == grafana.PROVISIONING_PATH for _, url, _ in calls))
            history = {kwargs["params"]["ruleUID"] for _, url, kwargs in calls if grafana.HISTORY_PATH in url}
            self.assertEqual(history, {"rule-home", "rule-decoy", "rule-away"})

    def test_an_extra_folder_is_staged_and_rules_are_still_read(self):
        def handler(method, url, kwargs):
            path = self._path(url)
            if path == grafana.FOLDERS_PATH:
                return 200, [{"uid": "Home/PRISM Alerts", "title": "Elsewhere"}], None
            if path == grafana.RULER_PATH:
                return 200, {}, None
            if path == grafana.STATES_PATH:
                return 200, {"data": {"groups": []}}, None
            if path in (grafana.SILENCES_PATH, grafana.ALERTS_PATH, grafana.SEARCH_PATH, grafana.ANNOTATIONS_PATH):
                return 200, [], None
            raise AssertionError(path)

        outcome, calls = run(grafana.poll, {"GRAFANA_READ_TOKEN": "grafana"}, {
            "GRAFANA_URL": "https://grafana.example.test",
        }, handler, target_scope={"project": ["Home/PRISM Alerts"]})
        self.assertFalse(outcome.failed, outcome.error_class)
        folder = next(record for record in outcome.records if record.dataset == "grafana_folders")
        self.assertEqual(folder.payload["uid"], "Home/PRISM Alerts")
        self.assertEqual(folder.payload["airport"], "Elsewhere")
        self.assertFalse(any(record.error_class == "out_of_scope" for record in outcome.records))
        self.assertIn(grafana.RULER_PATH, [self._path(url) for _, url, _ in calls])

    def test_history_walks_past_twenty_pages_inside_the_window(self):
        pages = {"n": 0}

        def handler(method, url, kwargs):
            path = self._path(url)
            if path == grafana.FOLDERS_PATH:
                self.assertEqual(kwargs["params"]["page"], 1)
                return 200, [{"uid": "folder-home", "title": "Home", "id": 7}], None
            if path == grafana.RULER_PATH:
                return 200, {"Home": [{"name": "PRISM Alerts", "rules": [
                    {"grafana_alert": {"uid": "rule-1", "namespace_uid": "folder-home", "title": "Temperature"}},
                ]}]}, None
            if path == grafana.STATES_PATH:
                return 200, {"data": {"groups": [
                    {"name": "PRISM Alerts", "file": "Home", "rules": [{"uid": "rule-1", "state": "firing"}]},
                ]}}, None
            if path == grafana.HISTORY_PATH:
                self.assertEqual(kwargs["params"]["from"], int(NOW.replace(year=2025).timestamp()))
                self.assertEqual(kwargs["params"]["limit"], 2)
                page = pages["n"]
                pages["n"] += 1
                if page < 21:
                    newest = int(NOW.timestamp() * 1000) - page * 86_400_000
                    older = newest - 3_600_000
                    return 200, {"data": {"values": [[newest, older], [
                        {"previous": "Normal", "current": "Alerting"},
                        {"previous": "Alerting", "current": "Normal"},
                    ]]}}, None
                return 200, {"data": {"values": [[int((NOW - timedelta(days=22)).timestamp() * 1000)], [{"previous": "Normal", "current": "Pending"}]]}}, None
            if path in (grafana.SILENCES_PATH, grafana.ALERTS_PATH, grafana.SEARCH_PATH, grafana.ANNOTATIONS_PATH):
                return 200, [], None
            raise AssertionError(path)

        with patch.object(grafana, "HISTORY_LIMIT", 2):
            outcome, calls = run(grafana.poll, {"GRAFANA_READ_TOKEN": "grafana"}, {
                "GRAFANA_URL": "https://grafana.example.test",
            }, handler)
        self.assertFalse(outcome.failed, outcome.error_class)
        history = [kwargs["params"]["to"] for _, url, kwargs in calls if grafana.HISTORY_PATH in url]
        self.assertEqual(len(history), 22)
        self.assertGreater(history[0], history[-1])
        stored = [record for record in outcome.records if record.dataset == "grafana_history" and record.state == "settled"]
        self.assertEqual(len(stored), 22)
        self.assertIn("rule-1:21", [record.source_record for record in stored])
        folder = next(record for record in outcome.records if record.dataset == "grafana_folders")
        self.assertEqual(folder.payload["title"], "Home")
        self.assertEqual(folder.payload["airport"], "Home")
        self._assert_folder_and_history_are_readable(folder, stored[-1])

    def test_folder_pages_continue_past_the_old_cap(self):
        def handler(method, url, kwargs):
            path = self._path(url)
            if path == grafana.FOLDERS_PATH:
                page = kwargs["params"]["page"]
                if page == 1:
                    return 200, [{"uid": "folder-home", "title": "Home", "id": 1}], None
                if page <= 22:
                    return 200, [{"uid": f"folder-{page}", "title": f"Folder {page}", "id": page}], None
                return 200, [], None
            if path == grafana.RULER_PATH:
                return 200, {}, None
            if path == grafana.STATES_PATH:
                return 200, {"data": {"groups": []}}, None
            if path in (grafana.SILENCES_PATH, grafana.ALERTS_PATH, grafana.SEARCH_PATH, grafana.ANNOTATIONS_PATH):
                return 200, [], None
            raise AssertionError(path)

        with patch.object(grafana, "FOLDER_PAGE", 1):
            outcome, calls = run(grafana.poll, {"GRAFANA_READ_TOKEN": "grafana"}, {
                "GRAFANA_URL": "https://grafana.example.test",
            }, handler)
        self.assertFalse(outcome.failed, outcome.error_class)
        folder_pages = [kwargs["params"]["page"] for _, url, kwargs in calls if self._path(url) == grafana.FOLDERS_PATH]
        self.assertEqual(folder_pages, list(range(1, 24)))
        stored = {record.source_record for record in outcome.records if record.dataset == "grafana_folders"}
        self.assertEqual(stored, {"folder-home", *(f"folder-{page}" for page in range(2, 23))})

    def _assert_wide_rows_are_readable(self, outcome):
        stored = {}
        for record in outcome.records:
            if record.state != "settled":
                continue
            stored.setdefault(record.dataset, []).append((record.source_record, NOW, NOW, record.payload))
        states = self._read("alert_state", stored)
        away = next(row for row in states.rows if row["uid"] == "rule-away")
        self.assertEqual(away["airport"], "Away Airport")
        folders = self._read("folder", stored)
        cloud = next(row for row in folders.rows if row["uid"] == "G9n53gO4z")
        self.assertEqual((cloud["title"], cloud["airport"]), ("GrafanaCloud", "GrafanaCloud"))
        silence = self._read("silence", stored).rows[0]
        self.assertEqual(silence["id"], "sil-1")
        self.assertEqual(silence["airport"], "Americus Airport")
        self.assertEqual(silence["comment"], "night")
        dashboard = self._read("dashboard", stored).rows[0]
        self.assertEqual(dashboard["url"], "/d/dash-1")
        self.assertEqual(dashboard["airport"], "Americus Airport")
        note = self._read("annotation", stored).rows[0]
        self.assertEqual(note["text"], "note")
        self.assertEqual(note["airport"], "Americus Airport")
        firing = self._read("alert_instance", stored).rows[0]
        self.assertEqual(firing["fingerprint"], "fp-1")
        self.assertEqual(firing["airport"], "Americus Airport")
        self.assertEqual(states.source["ref"], "grafana.grafana_states")

    def _assert_folder_and_history_are_readable(self, folder, history):
        stored = {
            "grafana_folders": [(folder.source_record, NOW, NOW, folder.payload)],
            "grafana_history": [(history.source_record, NOW, NOW, history.payload)],
        }
        folders = self._read("folder", stored)
        transitions = self._read("alert_history", stored)
        self.assertEqual(folders.rows, [{
            "source_record": "folder-home", "uid": "folder-home", "title": "Home",
            "parent_uid": None, "grafana_id": 7, "airport": "Home",
        }])
        self.assertEqual(transitions.rows[0]["uid"], "rule-1")
        self.assertEqual(transitions.rows[0]["current_state"], "Pending")
        self.assertEqual(transitions.rows[0]["airport"], "Home")
        self.assertEqual(transitions.source["ref"], "grafana.grafana_history")

    def _read(self, entity, stored):
        from apps.moab.read_models import staged as read_staged
        from apps.moab.scope import Scope

        scope = Scope("owner", frozenset({"devops"}), integration_keys=frozenset({"grafana"}))

        def facts(integration, dataset, domain, grants, fields=None):
            return stored.get(dataset, [])

        with (
            patch.object(read_staged, "connections", {"moab_ro": object()}),
            patch.object(read_staged.shared, "moab_staged_facts", side_effect=facts),
            patch.object(read_staged.shared, "moab_publication", return_value={"cadence_seconds": 300}),
        ):
            return read_staged._read("grafana", entity, scope)

    @staticmethod
    def _path(url):
        return url[url.index("/api"):].split("?", 1)[0]


def _service_account(directory):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ).decode()
    path = f"{directory}/service-account.json"
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({
            "type": "service_account",
            "client_email": "collector@example-project.iam.gserviceaccount.test",
            "private_key": pem,
        }, handle)
    return path, pem


def _report(*rows):
    return {"rows": [
        {
            "dimensionValues": [{"value": value} for value in dims],
            "metricValues": [{"value": str(metric)} for metric in metrics],
        }
        for dims, metrics in rows
    ]}


class AnalyticsTests(SimpleTestCase):
    def test_stages_each_report_for_the_bound_property_and_keeps_the_token(self):
        metadata = {
            "dimensions": [{"apiName": name} for name in (
                "country", "cohort", "cohortNthDay", "cohortNthWeek", "cohortNthMonth",
            )],
            "metrics": [{"apiName": name} for name in (
                "engagementRate", "cohortActiveUsers", "cohortTotalUsers",
            )],
        }
        with tempfile.TemporaryDirectory() as directory:
            path, private_key = _service_account(directory)

            def handler(method, url, kwargs):
                if url == analytics.TOKEN_URL:
                    self.assertNotIn(private_key, json.dumps(kwargs.get("data")))
                    return 200, {"access_token": "issued-token"}, None
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer issued-token")
                if url.endswith("/metadata"):
                    self.assertEqual(method, "GET")
                    return 200, metadata, None
                self.assertEqual(method, "POST")
                body = kwargs["json"]
                if url.endswith(":checkCompatibility"):
                    self.assertEqual(body["dimensions"], [{"name": "country"}])
                    return 200, {"metricCompatibilities": [
                        {"metricMetadata": {"apiName": "cohortActiveUsers"}},
                        {"metricMetadata": {"apiName": "totalUsers"}},
                    ]}, None
                self.assertEqual(body["dateRanges"], [{"startDate": "2025-12-16", "endDate": "today"}])
                names = tuple(item["name"] for item in body["dimensions"])
                if not names:
                    self.assertEqual(body["metrics"], [{"name": "engagementRate"}])
                if names == ("country",) and body["metrics"] != [{"name": "eventCount"}]:
                    self.assertEqual(body["metrics"], [{"name": "totalUsers"}])
                sample = {
                    ("hostName",): (["www.example.test"], [9]),
                    ("date",): (["20200101"], [4, 3]),
                    ("pagePath",): (["/"], [7, 5]),
                    ("sessionSource", "sessionMedium"): (["google", "organic"], [6, 4]),
                    ("eventName",): (["page_view"], [5, 4]),
                    ("country",): (["US"], [4]),
                    (): ([], ["0.25"]),
                }[names]
                if names == ("country",) and body["metrics"] == [{"name": "eventCount"}]:
                    return 400, {}, None
                if names in {("hostName",), ("pagePath",), ("sessionSource", "sessionMedium")}:
                    offset = body["offset"]
                    dimensions, metrics = sample
                    rows = _report(*[
                        ([f"{dimensions[0]}-{i}", *dimensions[1:]], metrics)
                        for i in range(offset, min(offset + body["limit"], 21))
                    ])
                    return 200, {**rows, "rowCount": 21, "metadata": {"timeZone": "UTC"},
                                 "dimensionHeaders": [{"name": name} for name in names]}, None
                return 200, _report(sample), None

            with patch.object(analytics, "PAGE_SIZE", 20):
                outcome, calls = run(
                    analytics.poll, {"GOOGLE_APPLICATION_CREDENTIALS": path}, {"GA_PROPERTY_IDS": "111"}, handler,
                )
        self.assertFalse(outcome.failed)
        self.assertEqual([r.payload for r in outcome.records if r.dataset == "report_metadata"], [metadata])
        self.assertIn("issued-token", outcome.secrets)
        self.assertIn(private_key, outcome.secrets)
        stored = json.dumps([record.payload for record in outcome.records])
        self.assertNotIn("issued-token", stored)
        self.assertNotIn(private_key, stored)
        self.assertEqual(
            {record.dataset for record in outcome.records},
            {"host_name", "daily_traffic", "top_page", "traffic_source", "event", "report_page", "report_metadata"},
        )
        self.assertTrue(all(record.scope == {"account": "111"} for record in outcome.records))
        self.assertEqual(len([url for url in urls(calls) if url.endswith(":runReport")]), 11)
        for dataset in ("host_name", "top_page", "traffic_source"):
            self.assertEqual(sum(r.dataset == dataset for r in outcome.records), 21)
        host_page = next(r.payload["response"] for r in outcome.records
                         if r.dataset == "report_page" and r.payload["report"] == "host_name")
        self.assertEqual(host_page["rowCount"], 21)
        self.assertEqual(host_page["metadata"], {"timeZone": "UTC"})
        self.assertEqual(host_page["dimensionHeaders"], [{"name": "hostName"}])
        self.assertTrue(any(r.dataset == "daily_traffic" and r.payload["dimensions"]["date"] == "20200101"
                            for r in outcome.records))

    def test_a_property_that_fails_does_not_drop_the_other(self):
        with tempfile.TemporaryDirectory() as directory:
            path, _private_key = _service_account(directory)

            def handler(method, url, kwargs):
                if url == analytics.TOKEN_URL:
                    return 200, {"access_token": "issued-token"}, None
                if "/properties/222:" in url:
                    return 500, {}, None
                if url.endswith("/metadata"):
                    return 200, {"dimensions": [], "metrics": []}, None
                names = [item["name"] for item in kwargs["json"]["dimensions"]]
                if names == ["eventName"]:
                    return 200, _report((["page_view"], [1, 1])), None
                if names == ["hostName"]:
                    return 200, _report((["www.one.test"], [1])), None
                if names == ["date"]:
                    return 200, _report((["20261215"], [1, 1])), None
                if names == ["pagePath"]:
                    return 200, _report((["/"], [1, 1])), None
                return 200, _report((["(direct)", "(none)"], [1, 1])), None

            outcome, _calls = run(
                analytics.poll, {"GOOGLE_APPLICATION_CREDENTIALS": path}, {"GA_PROPERTY_IDS": "111, 222, 111"}, handler,
            )
        self.assertTrue(outcome.failed)
        staged = [record for record in outcome.records if record.scope == {"account": "111"} and record.state == "settled"]
        self.assertTrue(staged)
        failed = [record for record in outcome.records if record.state == "failed"]
        self.assertEqual([record.source_record for record in failed], ["222"])
        self.assertNotIn("issued-token", json.dumps([record.payload for record in outcome.records]))

    def test_budget_pause_resumes_the_unread_page(self):
        def handler(method, url, kwargs):
            if url == analytics.TOKEN_URL:
                return 200, {"access_token": "issued-token"}, None
            if url.endswith("/metadata"):
                self.fail("The resumed property already has a report plan.")
            offset = kwargs["json"]["offset"]
            if offset == 1 and not resumed:
                raise BudgetExhausted("analytics")
            return 200, {**_report(([f"host-{offset}.test"], [3])), "rowCount": 2}, None

        settings = {"GA_PROPERTY_IDS": "111"}
        plan = {"properties": ["111"], "property": "111",
                "reports": [analytics.REPORTS[0]], "offset": 0, "report_index": 0,
                "window_start": "2025-12-16"}
        resumed = False
        with tempfile.TemporaryDirectory() as directory, patch.object(analytics, "PAGE_SIZE", 1):
            path, _ = _service_account(directory)
            credentials = {"GOOGLE_APPLICATION_CREDENTIALS": path}
            first, _ = run(analytics.poll, credentials, settings, handler, cursor=plan)
            self.assertTrue(first.budget_limited)
            self.assertEqual(first.cursor["offset"], 1)
            resumed = True
            second, _ = run(analytics.poll, credentials, settings, handler, cursor=first.cursor)
        self.assertEqual(second.cursor, {})
        self.assertFalse(second.failed)
        self.assertEqual([r.payload["dimensions"]["hostName"] for r in first.records + second.records
                          if r.dataset == "host_name"], ["host-0.test", "host-1.test"])

    def test_missing_configuration_makes_no_request(self):
        def handler(method, url, kwargs):
            raise AssertionError(url)

        with self.assertRaises(NotConfigured):
            run(analytics.poll, {}, {}, handler)
        with self.assertRaises(NotConfigured):
            run(analytics.poll, {"GOOGLE_APPLICATION_CREDENTIALS": "/missing.json"}, {}, handler)
        with self.assertRaises(PollError) as raised:
            run(analytics.poll, {"GOOGLE_APPLICATION_CREDENTIALS": "/missing.json"}, {"GA_PROPERTY_IDS": "UA-1"}, handler)
        self.assertEqual(raised.exception.error_class, "invalid_settings")
