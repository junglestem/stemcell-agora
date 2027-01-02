import json
import os
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psycopg
from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import SimpleTestCase, TestCase

from apps.commondata.capture_health import dataset_health, list_capture_health
from apps.commondata.capture_health_loop import refresh_if_due
from apps.commondata.collector.dispatch import DISPATCH_INTERVAL, LOCK_KEY, ElapsedClock, dispatch_due
from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.http import Response
from apps.commondata.collector.pollers import REGISTRY, godaddy, grafana, meta, plaid, proxmox, quickbooks, render, square
from apps.commondata.collector.website_sites import seed_rows
from apps.commondata.collector import schedule, vault
from apps.commondata.collector.health import reconcile_integration_health
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.stage import Outcome, Record, stage_records
from apps.commondata.dbroles import relation_grants
from apps.logs.models import LogEntry
from apps.notifications.models import NotificationEvent
from apps.commondata.management.commands.seed_collector_config import bind_scope, scrub_settings
from config.db_router import ModuleRouter
from config.testkit import RealCommitTestCase, World


class GrafanaBindingTests(SimpleTestCase):
    def test_bind_scope_clears_a_project_allow_list(self):
        scope = bind_scope("grafana", {"INFLUX_PRISM_BUCKET": "stemcell-moab-prism"},
                           {"project": ["stemcell-moab-prism", "Home/PRISM Alerts"]})
        self.assertEqual(scope, {})
        again = bind_scope("grafana", {"INFLUX_PRISM_BUCKET": "stemcell-moab-prism"}, scope)
        self.assertEqual(again, {})

    def test_bind_scope_clears_an_operator_selector(self):
        scope = bind_scope("grafana", {"GRAFANA_URL": "https://grafana.example.test"},
                           {"project": ["Home/PRISM Alerts", "production-prism"]})
        self.assertEqual(scope, {})

    def test_a_fresh_binding_stays_empty(self):
        self.assertEqual(bind_scope("grafana", {"INFLUX_PRISM_BUCKET": "stemcell-moab-prism"}, None), {})
        self.assertEqual(bind_scope("grafana", {}, {"project": ["stemcell-moab-prism"]}), {})

    def test_scrub_settings_drops_influx_keys(self):
        document = scrub_settings("grafana", {
            "GRAFANA_URL": "https://grafana.example.test",
            "INFLUX_URL": "https://influx.example.test",
            "INFLUX_PRISM_BUCKET": "stemcell-moab-prism",
        })
        self.assertEqual(document, {"GRAFANA_URL": "https://grafana.example.test"})
        self.assertEqual(scrub_settings("github", {"INFLUX_URL": "keep"}), {"INFLUX_URL": "keep"})


class SeedTests(TestCase):
    def test_analytics_stages_returned_properties_outside_the_configured_binding(self):
        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled FROM collector_integration WHERE integration_key = 'analytics'")
            self.assertEqual(cursor.fetchone(), (False,))
            integration = {"key": "analytics", "org_node_id": world.acme_root.pk,
                           "rbac_domain": "sales_marketing", "public": False, "target_scope": {"account": ["111"]}}
            record = Record("report_page", "222:daily:0", {"property_id": "222", "response": {"rowCount": 21}},
                            scope={"account": "222"}, snapshot=True)
            self.assertEqual(stage_records(cursor, integration, [record], datetime.now(timezone.utc)), 1)
            cursor.execute("""
                SELECT f.payload->'response'->>'rowCount'
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'analytics' AND e.dataset = 'report_page'
            """)
            self.assertEqual(cursor.fetchone(), ("21",))

    def test_seed_and_reconcile_bind_configured_sources(self):
        world = World()
        integration_settings = json.dumps({
            "QBO_REALM_ID": "1234", "PLAID_ITEM_ID": "item-home", "SQUARE_LOCATION_IDS": "LOC1, LOC2",
            "RENDER_OWNER_ID": "tea-home",
        })
        expected = {
            "quickbooks": {"account": ["1234"]}, "plaid": {"account": ["item-home"]},
            "square": {"site": ["LOC1", "LOC2"]}, "render": {"account": ["tea-home"]},
        }

        def bindings():
            with connection.cursor() as cursor:
                cursor.execute("SELECT integration_key, target_scope::text FROM collector_integration")
                return {key: json.loads(scope) for key, scope in cursor.fetchall() if key in expected}

        def grafana_row():
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT settings, target_scope
                    FROM collector_integration WHERE integration_key = 'grafana'
                """)
                settings_raw, scope_raw = cursor.fetchone()
            document = json.loads(settings_raw) if isinstance(settings_raw, str) else settings_raw
            scope = json.loads(scope_raw) if isinstance(scope_raw, str) else scope_raw
            return document, scope

        call_command("seed_collector_config", org_node_id=world.acme_root.pk,
                     integration_settings=integration_settings, stdout=StringIO())
        self.assertEqual(bindings(), expected)
        document, scope = grafana_row()
        self.assertEqual(scope, {})
        self.assertNotIn("INFLUX_URL", document)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET target_scope = '{}'::jsonb")
            cursor.execute("""
                UPDATE collector_integration
                SET target_scope = '{"project":["Home/PRISM Alerts","stemcell-moab-prism"]}'::jsonb,
                    settings = settings || '{"INFLUX_URL":"https://influx.example.test","INFLUX_PRISM_BUCKET":"stemcell-moab-prism"}'::jsonb
                WHERE integration_key = 'grafana'
            """)
            cursor.execute("""
                UPDATE collector_integration SET settings = settings - 'PLAID_ITEM_ID'
                WHERE integration_key = 'plaid'
            """)
        world.acme.slug = "junglestem"
        world.acme.save(update_fields=["slug"])
        with patch.dict(os.environ, {"PLAID_ITEM_ID": "item-home", "INFLUX_PRISM_BUCKET": "stemcell-moab-prism"}):
            call_command("reconcile_junglestem_moab", stdout=StringIO())
            self.assertEqual(bindings(), expected)
            document, scope = grafana_row()
            self.assertEqual(scope, {})
            self.assertNotIn("INFLUX_URL", document)
            self.assertNotIn("INFLUX_PRISM_BUCKET", document)
            call_command("reconcile_junglestem_moab", stdout=StringIO())
        self.assertEqual(bindings(), expected)
        _, scope = grafana_row()
        self.assertEqual(scope, {})

    def test_seed_inserts_fifteen_disabled_rows_and_leaves_existing_rows_unchanged(self):
        node_id = str(World().north.pk)
        output = StringIO()
        call_command("seed_collector_config", "--org-node-id", node_id, "--integration-settings",
                     '{"QBO_REALM_ID":"1234","QBO_ENVIRONMENT":"production","PROXMOX_HOST":"proxmox.example.test","PLAID_ENVIRONMENT":"production","PLAID_ITEM_ID":"item-home"}',
                     stdout=output)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT integration_key, enabled, cadence_seconds, credential_env, settings, rbac_domain, ctid, cadence_mode
                FROM collector_integration ORDER BY integration_key
            """)
            first = cursor.fetchall()
            self.assertEqual(len(first), 16)
            self.assertTrue(all(not enabled and cadence == 300 for _, enabled, cadence, *_ in first))
            by_key = {row[0]: row for row in first}
            self.assertEqual(set(by_key), set(REGISTRY))
            self.assertIs(REGISTRY["plaid_demo"], plaid)
            base = by_key["plaid"]
            demo = by_key["plaid_demo"]
            self.assertEqual(demo[3], base[3])
            self.assertEqual(demo[7], "manual")
            self.assertEqual(json.loads(demo[4]), {
                "PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEM_ID": "item-home",
            })
            self.assertEqual(json.loads(base[4])["PLAID_ENVIRONMENT"], "production")
            self.assertEqual((by_key["proxmox"][3], json.loads(by_key["proxmox"][4])), (
                ["PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"], {"PROXMOX_HOST": "proxmox.example.test"},
            ))
            self.assertEqual(json.loads(by_key["homeassistant"][4]), {"HOMEASSISTANT_URL": None})
            self.assertEqual(json.loads(by_key["websites"][4]), {"sites": seed_rows()})
            self.assertEqual(by_key["websites"][3], [])
            self.assertEqual(by_key["github"][3], ["GITHUB_TOKEN"])
            self.assertEqual(by_key["grafana"][3], ["GRAFANA_READ_TOKEN"])
            self.assertEqual(json.loads(by_key["grafana"][4]), {
                "GRAFANA_URL": "https://junglestem.grafana.net/",
            })
            self.assertIs(REGISTRY["quickbooks_demo"], quickbooks)
            qbo_demo = by_key["quickbooks_demo"]
            self.assertEqual(qbo_demo[3], by_key["quickbooks"][3])
            self.assertEqual(qbo_demo[7], "manual")
            self.assertEqual(json.loads(qbo_demo[4]), {
                "QBO_ENVIRONMENT": "sandbox", "QBO_REALM_ID": "9341458600290816",
            })
            self.assertEqual(json.loads(by_key["quickbooks"][4]), {
                "QBO_ENVIRONMENT": "production", "QBO_REALM_ID": "1234",
            })
            cursor.execute("""
                SELECT 1 FROM public.collector_credential WHERE integration_key = 'quickbooks_demo'
                UNION ALL
                SELECT 1 FROM collector_secret.oauth_token WHERE integration_key = 'quickbooks_demo'
            """)
            self.assertIsNone(cursor.fetchone())
            self.assertEqual(
                {row[0] for row in first if row[5] == "finance"}, {"plaid", "plaid_demo", "quickbooks", "quickbooks_demo", "square"},
            )
            self.assertEqual({row[0] for row in first if row[5] == "sales_marketing"}, {"analytics", "meta"})
            self.assertTrue(all(row[5] == "operations" for row in first
                                if row[0] not in {"plaid", "plaid_demo", "quickbooks", "quickbooks_demo", "square", "analytics", "meta"}))
            self.assertNotIn("ga4", by_key)
            self.assertEqual(by_key["analytics"][3], ["GOOGLE_APPLICATION_CREDENTIALS"])
            self.assertEqual(json.loads(by_key["analytics"][4]), {"GA_PROPERTY_IDS": None})
            self.assertFalse(by_key["analytics"][1])
            cursor.execute("SELECT integration_key, target_scope FROM collector_integration")
            scopes = {key: json.loads(raw) if isinstance(raw, str) else raw for key, raw in cursor.fetchall()}
            self.assertEqual(scopes["grafana"], {})
            self.assertEqual(scopes["github"], {"account": ["junglestem"]})
            self.assertEqual(scopes["plaid"], {"account": ["item-home"]})
            self.assertEqual(scopes["plaid_demo"], scopes["plaid"])
            self.assertEqual(scopes["quickbooks"], {"account": ["1234"]})
            self.assertEqual(scopes["quickbooks_demo"], {"account": ["9341458600290816"]})
            self.assertTrue(all(value == {} for key, value in scopes.items()
                                if key not in {"github", "plaid", "plaid_demo", "quickbooks", "quickbooks_demo"}))

            call_command("seed_collector_config", "--org-node-id", node_id, stdout=output)
            cursor.execute("""
                SELECT integration_key, enabled, cadence_seconds, credential_env, settings, rbac_domain, ctid, cadence_mode
                FROM collector_integration ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), first)
        self.assertEqual(output.getvalue().splitlines(), [
            "Created 16 disabled collector integrations", "Created 0 disabled collector integrations",
        ])

    def test_fresh_seed_omits_the_influx_bucket_when_the_environment_sets_it(self):
        node_id = str(World().north.pk)
        with patch.dict(os.environ, {"INFLUX_PRISM_BUCKET": "stemcell-moab-prism"}):
            call_command("seed_collector_config", "--org-node-id", node_id, stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT settings, target_scope FROM collector_integration WHERE integration_key = 'grafana'
            """)
            settings_raw, scope_raw = cursor.fetchone()
        document = json.loads(settings_raw) if isinstance(settings_raw, str) else settings_raw
        scope = json.loads(scope_raw) if isinstance(scope_raw, str) else scope_raw
        self.assertEqual(document, {"GRAFANA_URL": "https://junglestem.grafana.net/"})
        self.assertEqual(scope, {})

    def test_a_second_seed_keeps_an_edited_watched_list(self):
        node_id = str(World().north.pk)
        call_command("seed_collector_config", "--org-node-id", node_id, stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET settings = '{"sites": []}'::jsonb
                WHERE integration_key = 'websites'
            """)
            call_command("seed_collector_config", "--org-node-id", node_id, stdout=StringIO())
            cursor.execute("SELECT settings FROM collector_integration WHERE integration_key = 'websites'")
            raw = cursor.fetchone()[0]
        document = json.loads(raw) if isinstance(raw, str) else raw
        self.assertEqual(document, {"sites": []})

    def test_the_websites_backfill_fills_only_a_missing_list(self):
        import importlib

        node_id = str(World().north.pk)
        backfill = importlib.import_module("apps.commondata.migrations.0032_websites_watched_sites")
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_integration
                    (integration_key, org_node_id, rbac_domain, credential_env, settings)
                VALUES ('websites', %s, 'operations', '{}', '{}'::jsonb)
            """, [node_id])
            cursor.execute(backfill.FILL)
            self.assertEqual(self._websites_settings(cursor)["sites"], seed_rows())
            cursor.execute("""
                UPDATE collector_integration SET settings = '{"sites": []}'::jsonb
                WHERE integration_key = 'websites'
            """)
            cursor.execute(backfill.FILL)
            self.assertEqual(self._websites_settings(cursor)["sites"], [])
            cursor.execute(backfill.REVERT)
            self.assertEqual(self._websites_settings(cursor)["sites"], [])
            cursor.execute("""
                UPDATE collector_integration
                SET settings = jsonb_set(settings, '{sites}', %s::jsonb)
                WHERE integration_key = 'websites'
            """, [json.dumps(seed_rows())])
            cursor.execute(backfill.REVERT)
            cursor.execute("""
                SELECT settings ? 'sites' FROM collector_integration WHERE integration_key = 'websites'
            """)
            self.assertFalse(cursor.fetchone()[0])

    def _websites_settings(self, cursor):
        cursor.execute("SELECT settings FROM collector_integration WHERE integration_key = 'websites'")
        raw = cursor.fetchone()[0]
        return json.loads(raw) if isinstance(raw, str) else raw


class WebsitesRetentionTests(TestCase):
    """A removed site's staged rows age out on a later cycle that does not probe it."""

    def setUp(self):
        call_command("seed_collector_config", "--org-node-id", str(World().north.pk), stdout=StringIO())
        self.opened = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        self.kept = {
            "slug": "kept-test", "name": "Kept", "host": "kept.test", "url": "https://kept.test/",
        }
        self.gone = {
            "slug": "gone-test", "name": "Gone", "host": "gone.test", "url": "https://gone.test/",
        }
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute(
                "UPDATE collector_integration SET enabled = true, settings = settings || %s::jsonb WHERE integration_key = 'websites'",
                [json.dumps({"sites": [self.kept, self.gone]})],
            )

    def test_an_empty_watch_list_ages_out_every_removed_site_without_probing(self):
        self._cycle(self.opened, ["kept.test", "gone.test"])
        self.assertEqual(self._staged("gone-test"), (5, 5))
        self.assertEqual(self._staged("kept-test"), (5, 5))

        self._store([])
        inside = self.opened + timedelta(days=20)
        self._cycle(inside, [])
        self.assertEqual(self._staged("gone-test"), (5, 5))
        self.assertEqual(self._staged("kept-test"), (5, 5))

        self._cycle(self.opened + timedelta(days=31), [])
        self.assertEqual(self._staged("gone-test"), (0, 0))
        self.assertEqual(self._staged("kept-test"), (0, 0))

    def test_removing_one_site_ages_out_only_that_site_without_probing_it_again(self):
        self._cycle(self.opened, ["kept.test", "gone.test"])
        self._store([self.kept])

        inside = self.opened + timedelta(days=20)
        self._cycle(inside, ["kept.test"])
        self.assertEqual(self._staged("gone-test"), (5, 5))
        self.assertEqual(self._staged("kept-test"), (10, 5))

        self._cycle(self.opened + timedelta(days=31), ["kept.test"])
        self.assertEqual(self._staged("gone-test"), (0, 0))
        self.assertEqual(self._staged("kept-test"), (10, 5))

    def _store(self, sites):
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_integration SET settings = settings || %s::jsonb WHERE integration_key = 'websites'",
                [json.dumps({"sites": sites})],
            )

    def _cycle(self, now, hosts):
        seen = []

        class Prober:
            def dns(self, host):
                seen.append(host)
                return {"state": "up", "latency_ms": 1, "detail": "resolves"}

            def observe(self, host, url):
                return (
                    {"state": "up", "latency_ms": 4, "detail": "certificate valid", "cert_days_left": 70},
                    {"state": "up", "latency_ms": 12, "detail": "status 200", "status_code": 200},
                    {"state": "up", "latency_ms": None, "detail": "HTML page returned", "content_length": 8},
                )

        from apps.commondata.collector.pollers import websites

        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            self.assertTrue(cycle(
                connection, now=now, environ={}, registry={"websites": websites}, prober=Prober(),
            ))
        self.assertEqual(seen, hosts)

    def _staged(self, source):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT count(*) FROM facts_fact AS fact
                JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = 'websites' AND fact.source_record = %s
            """, [source])
            facts = cursor.fetchone()[0]
            cursor.execute("""
                SELECT count(*) FROM facts_record_current AS current
                JOIN facts_endpoint AS endpoint ON endpoint.id = current.endpoint_id
                WHERE endpoint.integration_key = 'websites' AND current.source_record = %s
            """, [source])
            current = cursor.fetchone()[0]
        return facts, current


class QuickBooksRotationTests(TestCase):
    def test_scheduled_cycles_rotate_and_reuse_the_encrypted_pair(self):
        self._assert_rotation({}, "sandbox", "sandbox-quickbooks.api.intuit.com")

    def test_production_cycles_seed_refresh_and_read_company_info(self):
        self._assert_rotation({"QBO_ENVIRONMENT": "production"}, "production", "quickbooks.api.intuit.com")

    def test_demo_cycles_rotate_and_stage_under_the_demo_key(self):
        self._assert_rotation({}, "sandbox", "sandbox-quickbooks.api.intuit.com",
                              integration_key="quickbooks_demo", realm="9341458600290816")

    def _assert_rotation(self, settings, environment, host, *, integration_key="quickbooks", realm="1234"):
        settings = {"QBO_REALM_ID": realm, **settings}
        call_command("seed_collector_config", "--org-node-id", str(World().north.pk),
                     "--integration-settings", json.dumps(settings), stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, credential_env = ARRAY['QBO_ACCESS_TOKEN'], request_budget = 1000000
                WHERE integration_key = %s
            """, (integration_key,))
        start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        key = Fernet.generate_key().decode()
        if integration_key == "quickbooks_demo":
            with connection.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO public.collector_credential (integration_key, name, ciphertext)
                    VALUES (%s, %s, %s)
                """, [
                    (integration_key, "QBO_CLIENT_ID", Fernet(key).encrypt(b"fixture-client")),
                    (integration_key, "QBO_CLIENT_SECRET", Fernet(key).encrypt(b"fixture-client-secret")),
                ])
        seed = {
            "system": f"{environment}-{realm}",
            "access_token": "fixture-original-access",
            "refresh_token": "fixture-original-refresh",
            "access_expires_at": (start + timedelta(minutes=15)).isoformat(),
            "refresh_expires_at": (start + timedelta(days=90)).isoformat(),
        }
        other_environment = "production" if environment == "sandbox" else "sandbox"
        wrong_seed = seed | {"system": f"{other_environment}-{realm}"}
        with patch.dict(os.environ, {"COLLECTOR_VAULT_KEY": key}):
            with patch("sys.stdin", StringIO(json.dumps(wrong_seed))):
                with self.assertRaisesRegex(CommandError, "realm does not match"):
                    call_command("seed_qbo_token", database=connection.alias, integration_key=integration_key, stdout=StringIO())
            with patch("sys.stdin", StringIO(json.dumps(seed))):
                call_command("seed_qbo_token", database=connection.alias, integration_key=integration_key, stdout=StringIO())
            with patch("sys.stdin", StringIO(json.dumps(seed))):
                with self.assertRaisesRegex(CommandError, "a token row already exists"):
                    call_command("seed_qbo_token", database=connection.alias, integration_key=integration_key, stdout=StringIO())

        presented = []
        refreshes = []
        company_reads = []

        def transport(method, url, **kwargs):
            if method == "POST":
                self.assertEqual(url, "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer")
                self.assertEqual(kwargs["auth"], ("fixture-client", "fixture-client-secret"))
                refreshes.append(kwargs["data"]["refresh_token"])
                if len(refreshes) == 2:
                    return Response(400, json.dumps({
                        "error": "invalid_grant", "error_description": "fixture-rotated-refresh",
                    }))
                return Response(200, json.dumps({
                    "access_token": "fixture-rotated-access", "refresh_token": "fixture-rotated-refresh",
                    "expires_in": 3600, "x_refresh_token_expires_in": 8640000,
                }))
            self.assertTrue(url.startswith(f"https://{host}/v3/company/{realm}/"))
            presented.append(kwargs["headers"]["Authorization"])
            params = kwargs.get("params") or {}
            query = params.get("query")
            if isinstance(query, str):
                entity = query.split(" FROM ", 1)[1].split(" ", 1)[0]
                if entity == "Invoice":
                    return Response(200, '{"QueryResponse":{"Invoice":[{"Id":"1","TxnDate":"2026-12-15"}]}}')
                return Response(200, '{"QueryResponse":{}}')
            if url.endswith("/preferences"):
                return Response(200, '{"Preferences":{"Id":"1"}}')
            if url == f"https://{host}/v3/company/{realm}/companyinfo/{realm}":
                company_reads.append(kwargs["headers"]["Authorization"])
                return Response(200, '{"CompanyInfo":{"Id":"1","MetaData":{"LastUpdatedTime":"2026-12-15T00:00:00Z"}}}')
            raise AssertionError(url)

        logs = []
        environ = {"COLLECTOR_VAULT_KEY": key, "QBO_CLIENT_ID": "fixture-client",
                   "QBO_CLIENT_SECRET": "fixture-client-secret"}
        with self.assertRaisesRegex(PollError, "qbo_token_realm_mismatch"):
            quickbooks.poll(
                environ, settings | {"QBO_ENVIRONMENT": other_environment}, now=start,
                timeout=(5, 30), state_cursor=None, http=None, connection=connection, integration_key=integration_key,
            )
        if integration_key == "quickbooks_demo":
            environ.update(QBO_CLIENT_ID="other-client", QBO_CLIENT_SECRET="other-client-secret")
        for minutes in (0, 5, 10, 55):
            cycle(connection, now=start + timedelta(minutes=minutes), environ=environ,
                  registry=REGISTRY, transport=transport, log=logs.append,
                  sleep=lambda seconds: None)

        self.assertEqual(refreshes, ["fixture-original-refresh", "fixture-rotated-refresh"])
        self.assertEqual(company_reads, ["Bearer fixture-original-access"] + ["Bearer fixture-rotated-access"] * 2)
        # This fixture returns an empty page for each ExchangeRate window.
        reads = len(quickbooks.READS) - 1 + len(quickbooks.exchange_windows(start))
        self.assertEqual(
            presented,
            ["Bearer fixture-original-access"] * reads + ["Bearer fixture-rotated-access"] * (reads * 2),
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT ciphertext FROM collector_secret.oauth_token WHERE integration_key = %s", (integration_key,))
            ciphertext = bytes(cursor.fetchone()[0])
            self.assertNotIn(b"fixture-rotated-refresh", ciphertext)
            pair = json.loads(Fernet(key).decrypt(ciphertext))
            self.assertEqual(pair, seed | {
                "access_token": "fixture-rotated-access",
                "refresh_token": "fixture-rotated-refresh",
                "access_expires_at": (start + timedelta(minutes=65)).isoformat(),
                "refresh_expires_at": (start + timedelta(days=100, minutes=5)).isoformat(),
            })
            cursor.execute("SELECT outcome, error_class FROM collector_run ORDER BY id")
            self.assertEqual(cursor.fetchall(), [("settled", None)] * 3 + [("failed", "qbo_refresh_invalid_grant")])
            cursor.execute("""
                SELECT latest_settled_fact_id FROM facts_endpoint
                WHERE integration_key = %s AND dataset = 'invoice'
            """, (integration_key,))
            self.assertIsNotNone(cursor.fetchone()[0])
        self.assertNotIn("fixture-", " ".join(logs))


class QuickBooksSweepHealthTests(TestCase):
    """A healthy multi-beat QuickBooks sweep stays covered. A failed dataset does not.

    jungleSTEM polls on a 300-second beat. Freshness is two beats. A slice returns
    after a minute and the next beat continues at the saved page, so a dataset
    read on the first slice is not read again until the sweep comes back around.
    Three slices is a 900-second gap. That gap must not raise Partial while the
    slices are succeeding. A dataset that comes back failed still does.
    """

    def test_a_three_beat_sweep_stays_connected_and_a_dataset_failure_still_surfaces(self):
        world = World()
        call_command(
            "seed_collector_config", "--org-node-id", str(world.north.pk),
            "--integration-settings", '{"QBO_REALM_ID":"1234"}', stdout=StringIO(),
        )
        start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        beat = 300
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, cadence_mode = 'auto', cadence_seconds = 300, aligned_beat_seconds = 300,
                    target_scope = %s::jsonb
                WHERE integration_key = 'quickbooks'
                RETURNING org_node_id, rbac_domain
            """, [json.dumps({"account": ["1234"]})])
            node_id, domain = cursor.fetchone()
            stage_records(cursor, {
                "key": "quickbooks", "org_node_id": node_id, "rbac_domain": domain,
                "public": False, "target_scope": {"account": ["1234"]},
            }, [
                Record(dataset, "one", {"TxnDate": "2026-12-15", "MetaData": {"LastUpdatedTime": "2026-12-15T00:00:00Z"},
                                        "AsOfDate": "2026-12-15"}, scope={"account": "1234"})
                for dataset in quickbooks.DATASETS
            ], start)
            cursor.execute("""
                UPDATE facts_fact AS fact SET staged_at = %s
                FROM facts_endpoint AS endpoint
                WHERE endpoint.id = fact.endpoint_id
                  AND endpoint.integration_key = 'quickbooks'
                  AND fact.observed_at = %s
            """, [start, start])
            cursor.execute("""
                INSERT INTO collector_state
                    (integration_key, due_at, last_success_at, cursor, consecutive_failures, cadence_anchor)
                VALUES ('quickbooks', %s, %s, %s::jsonb, 0, %s)
            """, [
                start + timedelta(seconds=beat), start,
                json.dumps({"index": 0, "start": 1}), start,
            ])

        asked = []
        fail = {"entity": None}
        pair = {"access_token": "fixture-token", "refresh_token": "fixture-refresh"}

        def transport(method, url, **kwargs):
            query = (kwargs.get("params") or {}).get("query")
            if not isinstance(query, str):
                raise AssertionError(url)
            entity = query.split(" FROM ", 1)[1].split(" ", 1)[0]
            asked.append(entity)
            if entity == fail["entity"]:
                return Response(200, json.dumps({"QueryResponse": {entity: [{"Name": "no-id"}]}}))
            return Response(200, json.dumps({"QueryResponse": {}}))

        def run(moment):
            cycle(
                connection, now=moment, environ={}, registry={"quickbooks": quickbooks},
                transport=transport, sleep=lambda seconds: None, completed=lambda: moment,
            )
            with connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE facts_fact AS fact SET staged_at = %s
                    FROM facts_endpoint AS endpoint
                    WHERE endpoint.id = fact.endpoint_id
                      AND endpoint.integration_key = 'quickbooks'
                      AND fact.observed_at = %s
                """, [moment, moment])
            reconcile_integration_health(connection, moment)

        def coverage(moment):
            with connection.cursor() as cursor:
                return dataset_health(cursor, ["quickbooks"], now=moment)["quickbooks"]

        def stored_cursor():
            with connection.cursor() as cursor:
                cursor.execute("SELECT cursor FROM collector_state WHERE integration_key = 'quickbooks'")
                document = cursor.fetchone()[0]
            return json.loads(document) if isinstance(document, str) else document

        def state():
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT due_at, partial_retries, last_success_at, consecutive_failures
                    FROM collector_state WHERE integration_key = 'quickbooks'
                """)
                return cursor.fetchone()

        third = start + timedelta(seconds=3 * beat)
        with patch.object(quickbooks, "access_pair", return_value=pair), patch.object(
            quickbooks, "CYCLE_SECONDS", 0,
        ), patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            for step in (1, 2, 3):
                run(start + timedelta(seconds=step * beat))
            self.assertEqual(asked, [name for name, _kind in quickbooks.READS[:3]])
            open_cursor = stored_cursor()
            self.assertEqual(open_cursor["index"], 3)
            self.assertEqual(open_cursor["start"], 1)
            self.assertTrue(quickbooks.continuation_covers_aged_datasets(open_cursor))
            badge, issues, _latest, seconds = coverage(third)
            self.assertEqual(seconds, beat)
            self.assertEqual(badge["value"], "Connected")
            self.assertNotIn("invoice (stale)", issues)
            self.assertFalse(any("(stale)" in issue or "(failed" in issue or "never staged" in issue for issue in issues))
            self.assertFalse(NotificationEvent.objects.filter(
                event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle="quickbooks", cleared_at__isnull=True,
            ).exists())
            due, retries, success, failures = state()
            self.assertEqual(due, third + timedelta(seconds=beat))
            self.assertEqual((retries, failures), (0, 0))
            self.assertEqual(success, third)

            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE collector_state SET cursor = %s::jsonb WHERE integration_key = 'quickbooks'",
                    [json.dumps({"index": 0, "start": 1, "sweep_grace": True})],
                )
            try:
                badge, issues, _latest, _seconds = coverage(third)
                self.assertEqual(badge["value"], "Connected")
                self.assertNotIn("invoice (stale)", issues)
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE collector_state SET cursor = %s::jsonb WHERE integration_key = 'quickbooks'",
                        [json.dumps(open_cursor)],
                    )

            quiet = third + timedelta(seconds=2 * beat + 1)
            badge, issues, _latest, _seconds = coverage(quiet)
            self.assertIn("invoice (stale)", issues)
            self.assertNotEqual(badge["value"], "Connected")

            fail["entity"] = quickbooks.READS[3][0]
            failed_at = start + timedelta(seconds=4 * beat)
            run(failed_at)
            self.assertEqual(asked[-1], fail["entity"])
            badge, issues, _latest, _seconds = coverage(failed_at)
            self.assertEqual(badge["value"], "Partial")
            self.assertIn(f"{fail['entity'].lower()} (failed: invalid_response)", issues)
            self.assertIn("invoice (stale)", issues)
            due, retries, success, failures = state()
            self.assertEqual(failures, 1)
            self.assertEqual(retries, 0)
            self.assertEqual(success, third)
            self.assertEqual(due, failed_at + timedelta(seconds=beat))


class SchedulerTests(TestCase):
    def setUp(self):
        call_command("seed_collector_config", "--org-node-id", str(World().north.pk))
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            # A full Square, UniFi, or QuickBooks sweep is more than the default
            # 60 requests. These tests stage a finished capture. The cap itself
            # is test_rate_controls.
            cursor.execute("UPDATE collector_integration SET request_budget = 1000000")
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key IN ('proxmox', 'plaid', 'square', 'github')
            """)
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('square', %s)",
                (self.now + timedelta(hours=1),),
            )

    def test_due_disabled_not_due_failure_and_skipped_configuration(self):
        seen = []

        def proxmox_poll(credentials, settings, **kwargs):
            seen.append(("proxmox", tuple(credentials)))
            return Outcome([Record("node_status", "pve", {"name": "pve", "token": "sekrit", "account_number": "1234"})])

        def plaid_poll(credentials, settings, **kwargs):
            seen.append(("plaid",))
            raise PollError("HTTP_401")

        def github_poll(credentials, settings, **kwargs):
            seen.append(("github",))
            raise NotConfigured()

        def boom(credentials, settings, **kwargs):
            raise AssertionError("not due or disabled")

        registry = {
            "proxmox": SimpleNamespace(poll=proxmox_poll),
            "plaid": SimpleNamespace(poll=plaid_poll),
            "github": SimpleNamespace(poll=github_poll),
            "square": SimpleNamespace(poll=boom),
            "homeassistant": SimpleNamespace(poll=boom),
        }
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry=registry)
        self.assertEqual(sorted(item[0] for item in seen), ["github", "plaid", "proxmox"])
        proxmox = next(item for item in seen if item[0] == "proxmox")
        self.assertEqual(set(proxmox[1]), {"PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"})

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT integration_key, outcome, error_class FROM collector_run ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), [
                ("github", "skipped", None), ("plaid", "failed", "HTTP_401"), ("proxmox", "settled", None),
            ])
            cursor.execute("""
                SELECT integration_key, consecutive_failures, last_error_class, last_success_at IS NOT NULL
                FROM collector_state ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), [
                ("github", 0, None, False), ("plaid", 1, "HTTP_401", False),
                ("proxmox", 0, None, True), ("square", 0, None, False),
            ])
            cursor.execute("SELECT due_at FROM collector_state WHERE integration_key = 'plaid'")
            self.assertEqual(cursor.fetchone()[0], self.now + timedelta(seconds=300))
            cursor.execute("""
                SELECT e.dataset, f.source_record, f.state, f.payload::text, f.error_class, e.latest_settled_fact_id IS NOT NULL
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                ORDER BY e.integration_key, e.dataset
            """)
            rows = cursor.fetchall()
        self.assertIn(("node_status", "pve", "settled", True), [
            (dataset, source, state, current) for dataset, source, state, payload, error, current in rows
        ])
        proxmox = next(row for row in rows if row[0] == "node_status")
        payload = json.loads(proxmox[3])
        self.assertEqual(payload["token"], {"present": True})
        self.assertEqual(payload["account_number"], "1234")
        self.assertEqual(payload["name"], "pve")
        self.assertIn(("_attempt", "poll", "failed", "HTTP_401", False), [
            (dataset, source, state, error, current) for dataset, source, state, payload, error, current in rows
        ])
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            self.assertFalse(cycle(connection, now=self.now, environ={}, registry=registry))

    def test_a_staging_error_does_not_stop_the_next_integration(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key IN ('github', 'proxmox')
            """)

        def github_poll(credentials, settings, **kwargs):
            return Outcome([Record("repository", "junglestem/example", {"name": "example"})])

        def proxmox_poll(credentials, settings, **kwargs):
            return Outcome([Record("node_status", "pve", {"name": "pve"})])

        def explode(cursor, integration, records, now, **kwargs):
            if integration["key"] == "github":
                raise RuntimeError("stage blew up")
            from apps.commondata.collector.stage import stage_records
            return stage_records(cursor, integration, records, now, **kwargs)

        with patch("apps.commondata.collector.schedule.stage_records", side_effect=explode), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry={
                "github": SimpleNamespace(poll=github_poll),
                "proxmox": SimpleNamespace(poll=proxmox_poll),
            })
        with connection.cursor() as cursor:
            cursor.execute("SELECT integration_key, outcome, error_class FROM collector_run ORDER BY integration_key")
            self.assertEqual(cursor.fetchall(), [
                ("github", "failed", "RuntimeError"), ("proxmox", "settled", None),
            ])

    def test_unknown_integration_is_isolated(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'render'")
        cycle(connection, now=self.now, environ={}, registry={})
        with connection.cursor() as cursor:
            cursor.execute("SELECT outcome, error_class FROM collector_run")
            self.assertEqual(cursor.fetchone(), ("failed", "unknown_integration"))

    def test_each_row_keeps_its_own_cadence(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, cadence_seconds = 60, cadence_mode = 'manual'
                WHERE integration_key = 'github'
            """)
            cursor.execute("UPDATE collector_integration SET enabled = true, cadence_seconds = 300 WHERE integration_key = 'proxmox'")
            cursor.execute("DELETE FROM collector_state")
        seen = []

        def poll(name):
            def inner(credentials, settings, **kwargs):
                seen.append(name)
                return Outcome([Record("row", name, {"ok": True})])
            return inner

        registry = {"github": SimpleNamespace(poll=poll("github")), "proxmox": SimpleNamespace(poll=poll("proxmox"))}
        dispatch_due(connection, now=self.now, environ={}, registry=registry)
        # The manual pin and Proxmox's first automatic read share this mark.
        # They launch in run order and keep their own cadence afterward.
        self.assertEqual(seen, ["github", "proxmox"])
        seen.clear()
        dispatch_due(connection, now=self.now + timedelta(seconds=60), environ={}, registry=registry)
        self.assertEqual(seen, ["github"])
        seen.clear()
        # One second before the pin. The wake waits for 120s and polls then, not at 119s.
        dispatch_due(
            connection, now=self.now + timedelta(seconds=119), environ={}, registry=registry,
            pause=lambda seconds: None,
        )
        self.assertEqual(seen, ["github"])
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT integration_key, count(*) FROM collector_run
                GROUP BY integration_key ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), [("github", 3), ("proxmox", 1)])

    def _only(self, key, *, cadence=300, rate=None):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, cadence_seconds = %s, rate_limit_per_minute = %s
                WHERE integration_key = %s
            """, (cadence, rate, key))
            cursor.execute("DELETE FROM collector_state WHERE integration_key = %s", (key,))

    def _state(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT due_at, consecutive_failures, last_success_at, last_error_class
                FROM collector_state WHERE integration_key = %s
            """, (key,))
            return cursor.fetchone()

    def test_grafana_annotation_failure_backs_off_with_healthy_siblings(self):
        self._only("grafana")

        def poll(credentials, settings, **kwargs):
            return grafana.poll(credentials, {"GRAFANA_URL": "https://grafana.example.test"}, **kwargs)

        def transport(method, url, **kwargs):
            if url.endswith(grafana.ANNOTATIONS_PATH):
                if fail_annotations:
                    return Response(500)
                return Response(200, json.dumps([{"id": 1, "time": int(moment.timestamp() * 1000)}]))
            if url.endswith(grafana.RULER_PATH):
                return Response(200, b"{}")
            if url.endswith(grafana.STATES_PATH):
                return Response(200, b'{"data":{"groups":[]}}')
            return Response(200, b"[]")

        moment = self.now
        for fail_annotations, verdict, error in ((True, "failed", "HTTP_500"), (False, "settled", None)):
            # On the failing run, the budget closes on the next dataset.
            with connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE collector_integration SET request_budget = %s WHERE integration_key = 'grafana'
                """, (5 if fail_annotations else 60,))
            cycle(
                connection, now=moment, environ={"GRAFANA_READ_TOKEN": "fixture"},
                registry={"grafana": SimpleNamespace(poll=poll)}, transport=transport,
                completed=lambda: moment,
            )
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT outcome, error_class, backoff_until
                    FROM collector_run JOIN collector_state USING (integration_key)
                    WHERE integration_key = 'grafana' ORDER BY id DESC LIMIT 1
                """)
                due = moment + timedelta(seconds=300)
                self.assertEqual(cursor.fetchone(), (verdict, error, due if fail_annotations else None))
                cursor.execute("""
                    SELECT f.state FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                    WHERE e.integration_key = 'grafana' AND e.dataset = %s
                    ORDER BY f.observed_at DESC LIMIT 1
                """, (grafana.ANNOTATIONS_DATASET,))
                self.assertEqual(cursor.fetchone(), (verdict,))
                cursor.execute("""
                    SELECT count(*) FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                    WHERE e.integration_key = 'grafana' AND e.dataset = %s AND f.state = 'settled'
                """, (grafana.FOLDERS_DATASET,))
                self.assertGreater(cursor.fetchone()[0], 0)
            moment = due

    def test_meta_retry_after_uses_failure_backoff(self):
        self._only("meta")

        def transport(method, url, **kwargs):
            if url.endswith("me/accounts"):
                return Response(200, b'{"data":[]}')
            self.assertTrue(url.endswith("me/adaccounts"))
            return Response(429, b"", {"Retry-After": "1399"})

        environ = {vault.KEY_ENV: Fernet.generate_key().decode()}
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_credential (integration_key, name, ciphertext)
                VALUES ('meta', %s, %s)
            """, (meta.TOKEN, vault.cipher(environ).encrypt(b"fixture")))
        cycle(
            connection, now=self.now, environ=environ,
            registry={"meta": meta}, transport=transport, completed=lambda: self.now,
        )
        due = self.now + timedelta(seconds=1399)
        self.assertEqual(self._state("meta"), (due, 1, None, "HTTP_429"))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT outcome, backoff_until, paced_continuation
                FROM collector_run JOIN collector_state USING (integration_key)
                WHERE integration_key = 'meta'
            """)
            self.assertEqual(cursor.fetchone(), ("failed", due, False))

    def test_a_429_with_retry_after_defers_the_next_attempt(self):
        self._only("proxmox")

        def poll(credentials, settings, **kwargs):
            kwargs["http"].request("GET", "https://api.example.test/v1/domains")
            return Outcome([Record("node_status", "pve", {"name": "pve"})])

        def transport(method, url, **kwargs):
            return Response(429, b"", {"Retry-After": "900", "RateLimit-Reset": "60"})

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry=registry, transport=transport, completed=lambda: self.now)
            due, failures, success, error = self._state("proxmox")
            self.assertEqual(error, "HTTP_429")
            self.assertEqual(failures, 1)
            self.assertIsNone(success)
            self.assertEqual(due, self.now + timedelta(seconds=900))
            cycle(
                connection, now=due - timedelta(seconds=6), environ={}, registry=registry,
                transport=transport, completed=lambda: self.now,
            )
            self.assertEqual(self._state("proxmox")[0], due)
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM collector_run WHERE integration_key = 'proxmox'")
                self.assertEqual(cursor.fetchone()[0], 1)

    def test_a_429_with_rate_limit_reset_waits_until_that_reset(self):
        """The reset is stored. The next due is that reset, and it is not snapped onto a later beat."""
        self._only("godaddy")

        def transport(method, url, **kwargs):
            return Response(429, b"", {
                "RateLimit-Limit": "600",
                "RateLimit-Remaining": "0",
                "RateLimit-Reset": "1399",
            })

        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(
                connection, now=self.now, environ={"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"},
                registry={"godaddy": godaddy}, transport=transport, completed=lambda: self.now,
            )
            due, failures, success, error = self._state("godaddy")
            self.assertEqual(error, "HTTP_429")
            self.assertEqual(failures, 1)
            self.assertIsNone(success)
            self.assertEqual(due, self.now + timedelta(seconds=1399))
            cycle(
                connection, now=due - timedelta(seconds=6),
                environ={"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"},
                registry={"godaddy": godaddy}, transport=transport, completed=lambda: self.now,
            )
            self.assertEqual(self._state("godaddy")[0], due)
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM collector_run WHERE integration_key = 'godaddy'")
                self.assertEqual(cursor.fetchone()[0], 1)
                cursor.execute("SELECT rate_limit FROM collector_state WHERE integration_key = 'godaddy'")
                stored_limit = cursor.fetchone()[0]
                if isinstance(stored_limit, str):
                    stored_limit = json.loads(stored_limit)
                self.assertEqual(stored_limit, {"limit": 600, "remaining": 0, "reset_seconds": 1399})

    def test_a_completed_godaddy_sweep_waits_until_the_reset(self):
        self._only("godaddy")
        credentials = {"GODADDY_API_KEY": "key", "GODADDY_API_SECRET": "secret"}

        def transport(method, url, **kwargs):
            if url.endswith("/v1/domains"):
                return Response(200, b'[{"domain": "example.com"}]', {"RateLimit-Remaining": "1"})
            self.assertTrue(url.endswith("/v1/domains/example.com/records"))
            return Response(200, b'[{"type": "A", "name": "@", "data": "192.0.2.1"}]', {
                "RateLimit-Limit": "600",
                "RateLimit-Remaining": "0",
                "RateLimit-Reset": "1399",
            })

        cycle(
            connection, now=self.now, environ=credentials, registry={"godaddy": godaddy},
            transport=transport, sleep=lambda _: None, completed=lambda: self.now,
        )

        self.assertEqual(self._state("godaddy"), (self.now + timedelta(seconds=1500), 0, self.now, None))
        with connection.cursor() as cursor:
            cursor.execute("SELECT cursor FROM collector_state WHERE integration_key = 'godaddy'")
            stored = cursor.fetchone()[0]
        self.assertEqual(json.loads(stored) if isinstance(stored, str) else stored, {})

    def test_a_paced_continuation_waits_until_the_reset(self):
        self._only("proxmox")

        def poll(credentials, settings, **kwargs):
            return Outcome(
                [Record("node_status", "pve", {"name": "pve"})],
                cursor={"pending": ["rest.example"]},
                resume_after=1399,
            )

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry=registry, completed=lambda: self.now)
            due, failures, success, error = self._state("proxmox")
            self.assertEqual(failures, 0)
            self.assertEqual(success, self.now)
            self.assertIsNone(error)
            self.assertEqual(due, self.now + timedelta(seconds=1500))
            with connection.cursor() as cursor:
                cursor.execute("SELECT cursor, throttle_streak FROM collector_state WHERE integration_key = 'proxmox'")
                stored, streak = cursor.fetchone()
            if isinstance(stored, str):
                stored = json.loads(stored)
            self.assertEqual(stored, {"pending": ["rest.example"]})
            self.assertEqual(streak, 0)
            self.assertFalse(cycle(
                connection, now=self.now + DISPATCH_INTERVAL, environ={}, registry=registry, completed=lambda: self.now,
            ))
            self.assertEqual(self._state("proxmox")[0], due)

    def test_an_existing_failure_count_caps_the_backoff_at_one_day(self):
        """A long failure streak stretches to the 24 hour cap and does not poll again while it waits."""
        self._only("proxmox")
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_state
                    (integration_key, due_at, consecutive_failures, last_error_class)
                VALUES ('proxmox', %s, 797, 'HTTP_429')
            """, (self.now - timedelta(seconds=300),))

        def poll(credentials, settings, **kwargs):
            kwargs["http"].request("GET", "https://api.example.test/v1/domains")

        def transport(method, url, **kwargs):
            return Response(429, b"", {"Retry-After": "1399"})

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        moment = self.now
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=moment, environ={}, registry=registry, transport=transport, completed=lambda: moment)
            due, failures, _, error = self._state("proxmox")
            self.assertEqual(error, "HTTP_429")
            self.assertEqual(failures, 798)
            self.assertEqual(due, moment + timedelta(seconds=86400))
            with connection.cursor() as cursor:
                cursor.execute("SELECT backoff_until FROM collector_state WHERE integration_key = 'proxmox'")
                self.assertEqual(cursor.fetchone()[0], due)
            cycle(
                connection, now=due - timedelta(seconds=6), environ={}, registry=registry,
                transport=transport, completed=lambda: moment,
            )
            self.assertEqual(self._state("proxmox")[:2], (due, 798))
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM collector_run WHERE integration_key = 'proxmox'")
                self.assertEqual(cursor.fetchone()[0], 1)
            cycle(connection, now=due, environ={}, registry=registry, transport=transport, completed=lambda: due)
            later, failures, _, _ = self._state("proxmox")
        self.assertEqual(failures, 799)
        self.assertEqual(later, due + timedelta(seconds=86400))
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT cadence_seconds, throttle_streak FROM collector_integration i "
                "JOIN collector_state s ON s.integration_key = i.integration_key "
                "WHERE i.integration_key = 'proxmox'"
            )
            self.assertEqual(cursor.fetchone(), (300, 0))

    def test_repeated_429s_replace_the_ordinary_next_mark(self):
        """A server wait replaces the next mark without changing the stored cadence."""
        self._only("proxmox")

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            kwargs["http"].request("GET", "https://api.example.test/v1/domains")

        hints = iter(("600", "601", "300"))

        def transport(method, url, **kwargs):
            return Response(429, b"", {"Retry-After": next(hints)})

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        moment = self.now
        calls = []
        waits = []
        rungs = []
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            for _ in range(3):
                cycle(connection, now=moment, environ={}, registry=registry, transport=transport, completed=lambda: moment)
                due, failures, _, _ = self._state("proxmox")
                waits.append(int((due - moment).total_seconds()))
                with connection.cursor() as cursor:
                    cursor.execute("""
                        SELECT i.cadence_seconds, s.cadence_anchor, s.partial_retries, s.paced_continuation
                        FROM collector_integration i JOIN collector_state s USING (integration_key)
                        WHERE i.integration_key = 'proxmox'
                    """)
                    cadence, anchor, partials, paced = cursor.fetchone()
                    rungs.append(cadence)
                    self.assertEqual(anchor, moment)
                    self.assertEqual((partials, paced), (0, False))
                self.assertFalse(cycle(
                    connection, now=due - timedelta(seconds=1), environ={}, registry=registry, transport=transport,
                ))
                moment = due
        self.assertEqual(calls, [self.now + timedelta(seconds=offset) for offset in (0, 600, 1201)])
        self.assertEqual(waits, [600, 601, 1200])
        self.assertEqual(rungs, [300, 300, 300])
        self.assertEqual(failures, 3)

    def test_a_success_resets_the_failure_count_after_429s(self):
        self._only("proxmox")
        calls = {"n": 0}

        def poll(credentials, settings, **kwargs):
            calls["n"] += 1
            if calls["n"] < 3:
                kwargs["http"].request("GET", "https://api.example.test/v1/domains")
            return _settled_proxmox()

        def transport(method, url, **kwargs):
            return Response(429, b"", {"Retry-After": "600"})

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        moment = self.now
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            for _ in range(2):
                cycle(connection, now=moment, environ={}, registry=registry, transport=transport, completed=lambda: moment)
                moment = self._state("proxmox")[0]
            cycle(connection, now=moment, environ={}, registry=registry, transport=transport, completed=lambda: moment)
        due, failures, success, error = self._state("proxmox")
        self.assertEqual(failures, 0)
        self.assertEqual(success, moment)
        self.assertEqual(due, moment + timedelta(seconds=300))
        self.assertIsNone(error)

    def test_a_429_after_elapsed_polling_waits_from_the_response(self):
        """A 429 that arrives after the tick started waits from the response. Retry-After is the floor."""
        self._only("proxmox")
        recorded = {"at": self.now}

        def sleep(seconds):
            recorded["at"] += timedelta(seconds=seconds)

        def poll(credentials, settings, **kwargs):
            sleep(120)
            kwargs["http"].request("GET", "https://api.example.test/v1/domains/example/records")

        def transport(method, url, **kwargs):
            return Response(429, b"", {"Retry-After": "600"})

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            dispatch_due(
                connection, now=self.now, environ={}, registry=registry, transport=transport,
                sleep=sleep, completed=lambda: recorded["at"],
            )
            due, failures, success, error = self._state("proxmox")
            self.assertEqual(error, "HTTP_429")
            self.assertEqual(failures, 1)
            self.assertIsNone(success)
            self.assertEqual(due, self.now + timedelta(seconds=720))
            for tick in (self.now + timedelta(seconds=120), due - DISPATCH_INTERVAL - timedelta(seconds=1)):
                dispatch_due(
                    connection, now=tick, environ={}, registry=registry, transport=transport,
                    sleep=sleep, completed=lambda: recorded["at"],
                )
                self.assertEqual(self._state("proxmox")[0], due)
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM collector_run WHERE integration_key = 'proxmox'")
                self.assertEqual(cursor.fetchone()[0], 1)
            dispatch_due(
                connection, now=due, environ={}, registry=registry, transport=transport,
                sleep=sleep, completed=lambda: recorded["at"],
            )
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM collector_run WHERE integration_key = 'proxmox'")
                self.assertEqual(cursor.fetchone()[0], 2)

    def test_a_configured_rate_spreads_the_calls_in_the_cycle(self):
        self._only("proxmox", rate=30)
        clock = {"t": 0.0}
        pauses = []

        def sleep(seconds):
            pauses.append(seconds)
            clock["t"] += seconds

        def poll(credentials, settings, **kwargs):
            for _ in range(3):
                kwargs["http"].request("GET", "https://pve.example.test/api")
            return _settled_proxmox()

        def transport(method, url, **kwargs):
            return Response(200, b"{}")

        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(
                connection, now=self.now, environ={}, registry={"proxmox": SimpleNamespace(poll=poll)},
                transport=transport, sleep=sleep, clock=lambda: clock["t"],
            )
        self.assertEqual(pauses, [2.0, 2.0])
        due, failures, success, _ = self._state("proxmox")
        self.assertEqual(failures, 0)
        self.assertEqual(success, self.now)
        self.assertEqual(due, self.now + timedelta(seconds=300))

    def test_a_held_advisory_lock_skips_the_tick(self):
        seen = []

        def boom(credentials, settings, **kwargs):
            seen.append("called")
            raise AssertionError("overlapped poll")

        other = _session()
        try:
            self.assertTrue(other.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0])
            self.assertFalse(dispatch_due(connection, now=self.now, environ={}, registry={
                "proxmox": SimpleNamespace(poll=boom),
            }))
            self.assertEqual(seen, [])
        finally:
            other.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
            other.close()

    def test_a_closed_session_does_not_keep_the_next_tick_skipped(self):
        seen = []

        def proxmox_poll(credentials, settings, **kwargs):
            seen.append("proxmox")
            return Outcome([Record("node_status", "pve", {"name": "pve"})])

        other = _session()
        self.assertTrue(other.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0])
        other.close()
        self.assertTrue(dispatch_due(connection, now=self.now, environ={}, registry={
            "proxmox": SimpleNamespace(poll=proxmox_poll),
        }))
        self.assertEqual(seen, ["proxmox"])

    def test_square_stages_every_returned_row_for_a_site_binding(self):
        node_id, domain = self._enable("square", {"site": "LOC1"}, {"SQUARE_ENVIRONMENT": "sandbox"})
        dispatch_due(connection, now=self.now, environ={"SQUARE_ACCESS_TOKEN": "square-token-value"}, transport=_Transport(_square_handler))
        self._assert_square_rows_stay_on_their_node(domain, node_id)

    def test_dispatch_logs_rss_at_settlement_boundaries_and_cycle_end(self):
        def poll(credentials, settings, **kwargs):
            return Outcome([Record("node_status", "pve", {"name": "pve"})])

        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false WHERE integration_key <> 'proxmox'")
        logs = []
        self.assertTrue(dispatch_due(
            connection, now=self.now, environ={}, log=logs.append,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        ))
        readings = [
            dict(field.split("=", 1) for field in line.split()[1:])
            for line in logs if line.startswith("collector_memory ")
        ]
        self.assertEqual([row["event"] for row in readings], [
            "settlement_start", "settlement_end", "dispatch_cycle",
        ])
        self.assertEqual(readings[0]["run"], readings[1]["run"])
        self.assertEqual(readings[2]["wake"], self.now.isoformat())
        for row in readings:
            self.assertEqual(row["integration"], "proxmox")
            self.assertEqual(row["records"], "1")
            self.assertGreater(int(row["pid"]), 0)
            self.assertGreater(int(row["max_rss_kib"]), 0)
            if sys.platform == "linux":
                self.assertGreater(int(row["rss_kib"]), 0)

    def test_square_stages_every_returned_row_when_the_binding_is_empty(self):
        node_id, domain = self._enable("square", {}, {"SQUARE_ENVIRONMENT": "sandbox"})
        dispatch_due(connection, now=self.now, environ={"SQUARE_ACCESS_TOKEN": "square-token-value"}, transport=_Transport(_square_handler))
        self._assert_square_rows_stay_on_their_node(domain, node_id)

    def test_unifi_health_distinguishes_empty_classic_reads_from_failures(self):
        self._assert_unifi_classic_health(failure=False)

    def test_unifi_failed_site_read_is_visible_alongside_an_empty_site(self):
        self._assert_unifi_classic_health(failure=True)

    def _assert_unifi_classic_health(self, *, failure):
        self._enable("unifi_home", {"site": ["default"]}, {"UNIFI_HOME_URL": "https://unifi.example.test"})

        def transport(method, url, **kwargs):
            if url.endswith("/api/login"):
                return Response(200, "{}", cookies={"unifises": "session-secret"})
            if url.endswith("/logout"):
                return Response(200, "{}")
            if url.endswith("/api/self/sites"):
                data = [{"name": "default"}, {"name": "other"}]
            elif url.endswith("/cnt/alarm"):
                data = {"count": 0}
            elif url.endswith("/rest/radiusprofile"):
                data = [{"_id": "profile"}]
            elif failure and url.endswith("/other/stat/report/hourly.user"):
                return Response(500, "{}")
            else:
                data = []
            return Response(200, json.dumps({"meta": {"rc": "ok"}, "data": data}))

        dispatch_due(connection, now=self.now, environ={
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, transport=transport)
        with connection.cursor() as cursor:
            badge, issues, _, _seconds = dataset_health(cursor, ["unifi_home"], now=self.now)["unifi_home"]
            cursor.execute("""
                SELECT e.dataset, f.state, f.payload::text
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'unifi_home'
                  AND e.dataset IN ('list_alarm', '_empty.list_alarm', 'cnt_alarm')
            """)
            self.assertCountEqual(cursor.fetchall(), [
                ("_empty.list_alarm", "settled", '{"data": []}'),
                ("_empty.list_alarm", "settled", '{"data": []}'),
                ("cnt_alarm", "settled", '{"count": 0}'),
                ("cnt_alarm", "settled", '{"count": 0}'),
            ])
        if failure:
            self.assertEqual(badge["value"], "Partial")
            self.assertEqual(issues, ["stat_report_hourly.user (failed: HTTP_500)"])
        else:
            self.assertEqual(badge["value"], "Connected")
            self.assertEqual(issues, [])

    def test_unifi_empty_site_discovery_stays_in_dataset_health(self):
        """A controller that lists no sites still stages ``_empty.site`` and skips per-site reads."""
        self._enable("unifi_home", {"site": ["default"]}, {"UNIFI_HOME_URL": "https://unifi.example.test"})
        requested = []

        def transport(method, url, **kwargs):
            requested.append(url)
            if url.endswith("/api/login"):
                return Response(200, "{}", cookies={"unifises": "session-secret"})
            if url.endswith("/logout"):
                return Response(200, "{}")
            if "/api/s/" in url:
                raise AssertionError(url)
            return Response(200, json.dumps({"meta": {"rc": "ok"}, "data": []}))

        dispatch_due(connection, now=self.now, environ={
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, transport=transport)
        gets = [url for url in requested if "/api/" in url and not url.endswith("/api/login")]
        self.assertTrue(gets[0].endswith("/api/self/sites"))
        self.assertFalse(any("/api/s/" in url for url in requested))
        with connection.cursor() as cursor:
            badge, issues, _, _seconds = dataset_health(cursor, ["unifi_home"], now=self.now)["unifi_home"]
            cursor.execute("""
                SELECT f.source_record, f.state, f.payload::text
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'unifi_home' AND e.dataset = '_empty.site'
            """)
            self.assertEqual(cursor.fetchall(), [("controller", "settled", '{"data": []}')])
        self.assertNotIn("site (never staged)", issues)
        self.assertFalse(any(issue.startswith("site (") for issue in issues))
        self.assertEqual(badge["value"], "Partial")

    def test_unifi_stages_the_missing_tranche_when_the_binding_says_default(self):
        """Binding stays the classic name. Integration rows use the site UUID. Classic rows use ``default``."""
        site_id = "88f7af54-98f8-306a-a1c7-c9349722b1f6"
        device_id = "22222222-2222-2222-2222-222222222222"
        offline_id = "33333333-3333-3333-3333-333333333333"
        client_id = "44444444-4444-4444-4444-444444444444"
        self._enable("unifi_home", {"site": ["default"]}, {"UNIFI_HOME_URL": "https://unifi.example.test"})

        def transport(method, url, **kwargs):
            if url.endswith("/api/login"):
                return Response(200, json.dumps({"meta": {"rc": "ok"}}), cookies={"unifises": "session-secret"})
            if url.endswith("/logout"):
                return Response(200, "{}")
            if "/proxy/network/integration/" in url:
                if url.endswith("/v1/sites"):
                    body = {"data": [{
                        "id": site_id, "name": "Default", "internalReference": "default",
                    }], "totalCount": 1}
                elif url.endswith("/devices"):
                    body = {"data": [
                        {"id": device_id, "name": "Hall", "state": "online"},
                        {"id": offline_id, "name": "Closet", "state": "offline"},
                    ], "totalCount": 2}
                elif url.endswith("/clients"):
                    body = {"data": [{"id": client_id, "name": "Phone", "type": "WIRELESS"}], "totalCount": 1}
                elif url.endswith("/statistics/latest"):
                    body = {"uptimeSec": 9 if device_id in url else 0}
                else:
                    body = {
                        "id": device_id if device_id in url else offline_id,
                        "name": "Hall" if device_id in url else "Closet",
                        "firmwareVersion": "1.2.3",
                    }
                return Response(200, json.dumps(body))
            if url.endswith("/api/self/sites"):
                data = [{"name": "default", "desc": "Home"}]
            elif url.endswith("/stat/device-basic"):
                data = [{"_id": "basic-1", "name": "Hall", "model": "U6", "type": "uap"}]
            elif url.endswith("/stat/alluser"):
                data = [{"_id": "known-1", "name": "Phone", "hostname": "phone", "first_seen": 1, "last_seen": 2}]
            elif url.endswith("/list/alarm"):
                data = [{"_id": "alarm-1", "key": "EVT_AP_Restarted", "msg": "Access point restarted", "time": 3, "archived": False}]
            elif url.endswith("/rest/account"):
                data = [{"_id": "acct", "name": "wifi", "password": "radius-password-value"}]
            elif url.endswith("/rest/radiusprofile"):
                data = [{"_id": "rad", "name": "Default", "x_secret": "radius-shared-secret"}]
            else:
                data = [{"_id": "1", "name": "row"}]
            return Response(200, json.dumps({"meta": {"rc": "ok"}, "data": data}))

        dispatch_due(connection, now=self.now, environ={
            "UNIFI_HOME_API_KEY": "fixture-key",
            "UNIFI_HOME_USERNAME": "admin",
            "UNIFI_HOME_PASSWORD": "pw",
        }, transport=transport)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT target_scope::text FROM collector_integration WHERE integration_key = 'unifi_home'",
            )
            self.assertEqual(json.loads(cursor.fetchone()[0]), {"site": ["default"]})
            cursor.execute("""
                SELECT e.dataset, f.source_record
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'unifi_home' AND f.state = 'settled'
            """)
            rows = set(cursor.fetchall())
            cursor.execute("""
                SELECT payload::text FROM facts_fact f
                JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'unifi_home' AND e.dataset = 'rest_account' AND f.state = 'settled'
            """)
            account = cursor.fetchone()[0]
        for dataset, source in (
            ("client", f"{site_id}:{client_id}"),
            ("device", f"{site_id}:{device_id}"),
            ("device", f"{site_id}:{offline_id}"),
            ("device_detail", f"{site_id}:{device_id}"),
            ("device_detail", f"{site_id}:{offline_id}"),
            ("device_statistics", f"{site_id}:{device_id}"),
            ("device_statistics", f"{site_id}:{offline_id}"),
            ("stat_device-basic", "default:basic-1"),
            ("stat_alluser", "default:known-1"),
            ("list_alarm", "default:alarm-1"),
            ("rest_account", "default:acct"),
            ("rest_radiusprofile", "default:rad"),
        ):
            self.assertIn((dataset, source), rows)
        self.assertIn("wifi", account)
        self.assertIn('"present": true', account)
        self.assertNotIn("radius-password-value", account)
        stored = self._stored_text()
        self.assertNotIn("radius-password-value", stored)
        self.assertNotIn("radius-shared-secret", stored)
        self.assertNotIn("session-secret", stored)

    def test_square_drops_a_declared_site_that_disagrees_with_the_payload(self):
        node_id, domain = self._enable("square", {}, {"SQUARE_ENVIRONMENT": "sandbox"})

        def poll(credentials, settings, **kwargs):
            return Outcome([
                Record("payments", "pay-guest", {"id": "pay-guest", "location_id": "LOC2",
                                                   "created_at": "2026-12-15T00:00:00Z"}, scope={"site": "LOC2"}),
                Record("customers", "cust-1", {"created_at": "2026-12-15T00:00:00Z", "id": "cust-1"}),
                Record("payments", "pay-lie", {"id": "pay-lie", "location_id": "LOC9"}, scope={"site": "LOC1"}),
                Record("locations", "LOC2", {"id": "LOC2", "name": "Guest"}, scope={"site": "LOC2"}),
                Record("locations", "LOC-lie", {"id": "LOC9", "name": "Other"}, scope={"site": "LOC1"}),
            ])

        dispatch_due(connection, now=self.now, environ={"SQUARE_ACCESS_TOKEN": "square-token-value"}, registry={
            "square": SimpleNamespace(poll=poll),
        })
        stored = set(self._source_records())
        self.assertEqual(stored, {"pay-guest", "cust-1", "LOC2"})
        self.assertEqual(set(self._visible(domain, node_id)), stored)
        self.assertEqual(self._visible(domain, "00000000-0000-0000-0000-000000000000"), [])

    def test_plaid_stages_only_the_bound_item(self):
        node_id, domain = self._enable("plaid", {"account": "item-home"}, {"PLAID_ENVIRONMENT": "sandbox"})
        dispatch_due(connection, now=self.now, environ={
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access-token",
        }, transport=_Transport(_plaid_handler))
        stored = self._source_records()
        # Account and balance share a source key, and the liability reuses acc-other.
        # The guest transaction is staged; the item binding is what still narrows the read.
        expected = [
            "acc-home", "acc-home",
            "acc-other", "acc-other", "acc-other", "acc-other:0",
            "item-home",
            "tx-guest", "tx-home", "tx-old",
        ]
        self.assertEqual(stored, expected)
        self.assertEqual(self._visible(domain, node_id), expected)
        self.assertEqual(self._visible(domain, "00000000-0000-0000-0000-000000000000"), [])

    def test_plaid_demo_stages_through_the_plaid_poller(self):
        self._enable("plaid_demo", {"account": "item-home"}, {"PLAID_ENVIRONMENT": "sandbox"})
        dispatch_due(connection, now=self.now, environ={
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access-token",
        }, transport=_Transport(_plaid_handler))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.source_record
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'plaid_demo' AND e.dataset = 'item'
            """)
            self.assertEqual(cursor.fetchall(), [("item-home",)])

    def test_plaid_records_are_not_staged_for_an_empty_or_different_item(self):
        self._enable("plaid", {}, {"PLAID_ENVIRONMENT": "sandbox"})
        dispatch_due(connection, now=self.now, environ={
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access-token",
        }, transport=_Transport(_plaid_handler))
        self.assertEqual(self._source_records(), [])
        self._retarget("plaid", {"account": "item-other"})
        dispatch_due(connection, now=self.now, environ={
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "access-token",
        }, transport=_Transport(_plaid_handler))
        self.assertEqual(self._source_records(), [])

    def test_quickbooks_stages_only_for_its_bound_realm(self):
        document = {"QBO_REALM_ID": "1234"}
        pair = {"access_token": "fixture-token", "refresh_token": "fixture-refresh"}

        def invoice(method, url, **kwargs):
            self.assertTrue(url.startswith("https://sandbox-quickbooks.api.intuit.com/v3/company/1234/"))
            params = kwargs.get("params") or {}
            query = params.get("query")
            if isinstance(query, str):
                entity = query.split(" FROM ", 1)[1].split(" ", 1)[0]
                if entity == "Invoice":
                    return Response(200, '{"QueryResponse":{"Invoice":[{"Id":"invoice-current","RealmId":"1234","TxnDate":"2026-12-15"}]}}')
                if entity == "TaxClassification":
                    return Response(200, '{"QueryResponse":{"TaxClassification":[{"Id":"tax-class","Name":"Fixture"}]}}')
                return Response(200, '{"QueryResponse":{}}')
            if url.endswith("/preferences"):
                return Response(200, '{"Preferences":{"Id":"preferences"}}')
            if url.endswith("/companyinfo/1234"):
                return Response(200, '{"CompanyInfo":{"Id":"company-info","MetaData":{"LastUpdatedTime":"2026-12-15T00:00:00Z"}}}')
            raise AssertionError(url)

        with patch.object(quickbooks, "access_pair", return_value=pair):
            for scope in ({}, {"account": ["4321"]}):
                self._enable("quickbooks", scope, document)
                dispatch_due(connection, now=self.now, environ={}, transport=invoice, sleep=lambda seconds: None)
                self.assertEqual(self._source_records(), [])
            node, domain = self._enable("quickbooks", {"account": ["1234"]}, document)
            dispatch_due(connection, now=self.now, environ={}, transport=invoice, sleep=lambda seconds: None)
        # An empty catalog is shape for this realm, stored on ``_empty.{dataset}``
        # with the realm as its source. It is still admitted only for the bound account.
        data = {
            ("companyinfo", "company-info"),
            ("invoice", "invoice-current"),
            ("preferences", "preferences"),
            ("taxclassification", "tax-class"),
        }
        shape = {
            (f"_empty.{name}", "1234")
            for name in quickbooks.DATASETS
            if name not in {dataset for dataset, _source in data}
        }
        self.assertEqual(set(self._visible(domain, node, paired=True)), data | shape)
        self.assertEqual(self._visible(domain, "00000000-0000-0000-0000-000000000000"), [])

    def test_render_stages_only_for_its_bound_owner(self):
        document = {"RENDER_OWNER_ID": "tea-home"}
        credentials = {"RENDER_API_KEY": "fixture-render-token"}

        def render(method, url, kwargs):
            if url.endswith("/services"):
                self.assertEqual(kwargs["params"]["ownerId"], "tea-home")
                return 200, [{"cursor": "service-page", "service": {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv-home", "ownerId": "tea-home"}}], None
            if url.endswith("/deploys"):
                return 200, [{"deploy": {"id": "dep-home", "createdAt": "2026-12-15T00:00:00Z"}}], None
            raise AssertionError(url)

        for scope in ({}, {"account": ["tea-away"]}):
            self._enable("render", scope, document)
            dispatch_due(connection, now=self.now, environ=credentials, transport=_Transport(render))
            self.assertEqual(self._source_records(), [])
        node, domain = self._enable("render", {"account": ["tea-home"]}, document)
        dispatch_due(connection, now=self.now, environ=credentials, transport=_Transport(render))
        self.assertEqual(self._visible(domain, node), ["srv-home", "srv-home:dep-home"])

    def test_render_stages_previews_older_deploys_and_pages_past_the_old_cap(self):
        """A poll past the old 20-page cap stages the preview and the older deploy, and Ask can read both."""
        from apps.accounts.models import User
        from apps.moab import document_views, integrations
        from apps.moab.read_models import staged

        owner = "tea-home"
        services = [
            {
                "id": f"srv-{index}",
                "updatedAt": "2026-12-15T00:00:00Z",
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

        def render_api(method, url, kwargs):
            if url.endswith("/services"):
                self.assertEqual(kwargs["params"]["includePreviews"], "true")
                index = service_calls["n"]
                service_calls["n"] += 1
                if index >= len(services):
                    return 200, [], None
                return 200, [{"cursor": f"c{index}", "service": services[index]}], None
            service_id = url.rsplit("/services/", 1)[1].split("/deploys", 1)[0]
            index = deploy_calls.get(service_id, 0)
            deploy_calls[service_id] = index + 1
            if service_id != "srv-0" or index >= len(history):
                return 200, [], None
            return 200, [{"cursor": f"d{index}", "deploy": history[index]}], None

        node, domain = self._enable("render", {"account": [owner]}, {"RENDER_OWNER_ID": owner})
        with patch.object(render, "PAGE_SIZE", 1):
            dispatch_due(
                connection, now=self.now, environ={"RENDER_API_KEY": "fixture-render-token"},
                transport=_Transport(render_api),
            )
        self.assertGreater(service_calls["n"], 20)
        self.assertIn("srv-20", self._visible(domain, node))
        self.assertIn("srv-0:dep-old", self._visible(domain, node))
        self.assertIn("srv-0:dep-new", self._visible(domain, node))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT payload->>'name' FROM facts_fact WHERE source_record = 'srv-20'
            """)
            self.assertEqual(cursor.fetchone()[0], "preview-web")
        user = User.objects.get(email="olive@acme.example")
        with patch.object(staged, "connections", {"moab_ro": connection}), \
                patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}), \
                patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}):
            scope = document_views.scope_for(user)
            service_rows = {row["source_record"]: row for row in integrations.get("render").read("service", scope).rows}
            deploy_rows = {row["source_record"]: row for row in integrations.get("render").read("deploy", scope).rows}
        self.assertEqual(service_rows["srv-20"]["name"], "preview-web")
        self.assertEqual(service_rows["srv-20"]["region"], "oregon")
        self.assertEqual(deploy_rows["srv-0:dep-old"]["status"], "deactivated")
        self.assertEqual(deploy_rows["srv-0:dep-old"]["created_at"], "2026-01-01T00:00:00Z")
        self.assertEqual(deploy_rows["srv-0:dep-old"]["commit"], "abc123")
        self.assertEqual(deploy_rows["srv-0:dep-new"]["status"], "live")

    def test_influx_credentials_stage_nothing(self):
        self._enable("grafana", {}, {
            "INFLUX_URL": "https://influx.example.test", "INFLUX_ORG": "org",
            "INFLUX_PRISM_BUCKET": "production-prism",
        })
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET credential_env = ARRAY['INFLUX_PRISM_READ_TOKEN']
                WHERE integration_key = 'grafana'
            """)

        def transport(method, url, **kwargs):
            raise AssertionError(url)

        dispatch_due(connection, now=self.now, environ={
            "INFLUX_PRISM_READ_TOKEN": "fixture-influx-token",
        }, transport=transport)
        self.assertEqual(self._source_records(), [])
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM telemetry_measurement")
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_grafana_stages_every_folder_the_token_can_see(self):
        node_id, domain = self._enable("grafana", {}, {"GRAFANA_URL": "https://grafana.example.test"})
        transport = _Transport(_grafana_handler)
        dispatch_due(connection, now=self.now, environ={"GRAFANA_READ_TOKEN": "grafana-token"}, transport=transport)
        stored = self._source_records()
        text = self._stored_text()
        self.assertIn("rule-1:0", stored)
        self.assertIn("rule-away:0", stored)
        self.assertIn("rule-away", text)
        self.assertIn("folder-away", stored)
        self.assertIn("G9n53gO4z", stored)
        self.assertIn("-L-tI0O4z", stored)
        self.assertIn("GrafanaCloud", text)
        self.assertIn("PRISM Dashboards", text)
        self.assertIn("sil-1", stored)
        self.assertIn("dash-1", stored)
        self.assertIn("fp-1", stored)
        self.assertIn('"airport": "Americus Airport"', text)
        self.assertIn('"airport": "Away Airport"', text)
        search = next(index for index, (_, url, _) in enumerate(transport.calls) if url.endswith("/api/search"))
        body = next(index for index, (_, url, _) in enumerate(transport.calls) if "/api/dashboards/uid/" in url)
        self.assertLess(search, body)
        self.assertFalse(any("/api/v2/query" in url for _, url, _ in transport.calls))
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM telemetry_measurement")
            self.assertEqual(cursor.fetchone()[0], 0)
        self.assertEqual(self._visible(domain, node_id), sorted(stored))
        self.assertEqual(self._visible(domain, "00000000-0000-0000-0000-000000000000"), [])

    def test_a_stale_project_scope_drops_unscoped_grafana_records(self):
        self._enable("grafana", {"project": ["Home/PRISM Alerts"]}, {"GRAFANA_URL": "https://grafana.example.test"})
        transport = _Transport(_grafana_handler)
        dispatch_due(connection, now=self.now, environ={"GRAFANA_READ_TOKEN": "grafana-token"}, transport=transport)
        self.assertTrue(any(url.endswith("/api/folders") for _, url, _ in transport.calls))
        self.assertEqual(self._source_records(), [])

    def test_a_numeric_credential_is_not_stored(self):
        secret = "123456"
        self._enable("proxmox", {}, {"PROXMOX_HOST": "https://pve.example.test"})

        def proxmox_poll(credentials, settings, **kwargs):
            self.assertIn(secret, credentials.values())
            return Outcome([Record("node_status", "pve", {
                "sample": 123456, "label": secret, "ports": 7, "ok": True,
            })], cursor={"sample": 123456, "page": 3})

        dispatch_due(connection, now=self.now, environ={
            "PROXMOX_TOKEN_ID": "token-id", "PROXMOX_TOKEN_SECRET": secret,
        }, registry={"proxmox": SimpleNamespace(poll=proxmox_poll)})
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.payload::text, s.cursor::text
                FROM facts_fact f
                JOIN facts_endpoint e ON e.id = f.endpoint_id
                JOIN collector_state s ON s.integration_key = e.integration_key
            """)
            payload_text, cursor_text = cursor.fetchone()
        self.assertNotIn(secret, payload_text)
        self.assertNotIn(secret, cursor_text)
        payload, stored_cursor = json.loads(payload_text), json.loads(cursor_text)
        self.assertEqual(payload["sample"], "")
        self.assertEqual(payload["label"], "")
        self.assertEqual(payload["ports"], 7)
        self.assertIs(payload["ok"], True)
        self.assertEqual(stored_cursor, {"sample": "", "page": 3})

    def test_a_fractional_json_decimal_matching_a_credential_is_not_stored(self):
        accounts = (
            '{"accounts":[{"account_id":"acc-home","name":"Checking","balances":{"current":19.95}}],'
            '"item":{"item_id":"item-home"}}'
        )
        sync = (
            '{"added":[{"transaction_id":"tx-home","account_id":"acc-home","date":"2026-12-15",'
            '"amount":123456.0,"fee":123456.50,"ordinary":19.95}],'
            '"modified":[],"removed":[],"next_cursor":"done","has_more":false}'
        )

        liabilities = '{"liabilities":{"credit":[],"mortgage":[],"student":[]}}'

        def handler(method, url, kwargs):
            if url.endswith("/accounts/get") or url.endswith("/accounts/balance/get"):
                return 200, accounts, None
            if url.endswith("/liabilities/get"):
                return 200, liabilities, None
            if url.endswith("/transactions/sync"):
                return 200, sync, None
            raise AssertionError(url)

        for secret in ("0123456", "123456"):
            self._enable("plaid", {"account": "item-home"}, {"PLAID_ENVIRONMENT": "sandbox"})
            with connection.cursor() as cursor:
                cursor.execute("UPDATE facts_endpoint SET latest_settled_fact_id = NULL")
                cursor.execute("DELETE FROM facts_fact")
                cursor.execute("DELETE FROM facts_endpoint")
            dispatch_due(connection, now=self.now, environ={
                "PLAID_CLIENT_ID": "client-id", "PLAID_SECRET": secret, "PLAID_ACCESS_TOKEN": "access-token",
            }, transport=_Transport(handler))
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT f.source_record, f.payload::text
                    FROM facts_fact f
                    JOIN facts_endpoint e ON e.id = f.endpoint_id
                    WHERE e.integration_key = 'plaid'
                """)
                stored = {source: json.loads(payload) for source, payload in cursor.fetchall()}
            self.assertEqual(stored["tx-home"]["amount"], "")
            self.assertEqual(stored["tx-home"]["fee"], "123456.50")
            self.assertEqual(stored["tx-home"]["ordinary"], "19.95")
            self.assertEqual(stored["acc-home"]["balances"]["current"], "19.95")
            dumped = json.dumps(stored)
            self.assertNotIn("0123456", dumped)
            self.assertNotIn("123456.0", dumped)
            self.assertNotIn('"123456"', dumped)
            self.assertNotIn("access-token", dumped)
            self.assertNotIn("client-id", dumped)

    def _enable(self, key, target_scope, settings_document):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute(
                """
                UPDATE collector_integration
                SET enabled = true, target_scope = %s::jsonb, settings = %s::jsonb
                WHERE integration_key = %s
                """,
                [json.dumps(target_scope), json.dumps(settings_document), key],
            )
            cursor.execute("DELETE FROM collector_state WHERE integration_key = %s", [key])
            cursor.execute(
                "SELECT org_node_id::text, rbac_domain FROM collector_integration WHERE integration_key = %s", [key],
            )
            return cursor.fetchone()

    def _retarget(self, key, target_scope):
        """Point the same row at another binding and let the next dispatch run again."""
        with connection.cursor() as cursor:
            cursor.execute("UPDATE facts_endpoint SET latest_settled_fact_id = NULL")
            cursor.execute("DELETE FROM facts_fact")
            cursor.execute("DELETE FROM facts_endpoint")
            cursor.execute(
                "UPDATE collector_integration SET target_scope = %s::jsonb WHERE integration_key = %s",
                [json.dumps(target_scope), key],
            )
            cursor.execute("DELETE FROM collector_state WHERE integration_key = %s", [key])

    def _assert_square_rows_stay_on_their_node(self, domain, node_id):
        stored = self._source_records()
        self.assertEqual(set(stored), {
            "LOC1", "LOC2", "cust-1", "ba-1",
            "pay-home", "pay-guest", "ord-home", "ord-guest",
            "sub-home", "sub-guest", "po-home", "po-guest",
        })
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.source_record, e.dataset, f.payload->>'id', f.payload->>'location_id'
                FROM facts_fact f
                JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE f.source_record IN ('LOC1', 'LOC2', 'pay-home', 'pay-guest', 'cust-1', 'ba-1')
                ORDER BY f.source_record
            """)
            self.assertEqual(sorted(cursor.fetchall()), [
                ("LOC1", "locations", "LOC1", None),
                ("LOC2", "locations", "LOC2", None),
                ("ba-1", "bank_accounts", "ba-1", None),
                ("cust-1", "customers", "cust-1", None),
                ("pay-guest", "payments", "pay-guest", "LOC2"),
                ("pay-home", "payments", "pay-home", "LOC1"),
            ])
        self.assertEqual(set(self._visible(domain, node_id)), set(stored))
        self.assertEqual(self._visible(domain, "00000000-0000-0000-0000-000000000000"), [])

    def _source_records(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT source_record FROM facts_fact ORDER BY source_record")
            return [row[0] for row in cursor.fetchall()]

    def _stored_text(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT COALESCE(json_agg(payload), '[]'::json)::text FROM facts_fact")
            return cursor.fetchone()[0]

    def _visible(self, domain, node_id, *, paired=False):
        """Source records a scoped reader of this domain and node can see.

        ``paired`` returns ``(dataset, source_record)``. An empty catalog's source
        is the realm, so the dataset is what distinguishes that marker from a data row.

        This branch still has ``facts_scope_allows(text, uuid, boolean)``. Main's D6
        migration drops that function and enforces the same read through ``v_shared_facts``
        and ``app.fact_grants``. CI tests the merge, so the reader follows whichever one
        the database has.
        """
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regprocedure('facts_scope_allows(text, uuid, boolean)')")
            if cursor.fetchone()[0] is not None:
                cursor.execute("SELECT set_config('app.allowed_domains', %s, true)", [domain])
                cursor.execute("SELECT set_config('app.allowed_nodes', %s, true)", [node_id])
                cursor.execute("SELECT set_config('app.public_only', 'false', true)")
                if paired:
                    cursor.execute("""
                        SELECT e.dataset, f.source_record FROM facts_fact f
                        JOIN facts_endpoint e ON e.id = f.endpoint_id
                        WHERE facts_scope_allows(e.rbac_domain, e.org_node_id, e.public)
                        ORDER BY e.dataset, f.source_record
                    """)
                    return [tuple(row) for row in cursor.fetchall()]
                cursor.execute("""
                    SELECT f.source_record FROM facts_fact f
                    JOIN facts_endpoint e ON e.id = f.endpoint_id
                    WHERE facts_scope_allows(e.rbac_domain, e.org_node_id, e.public)
                    ORDER BY f.source_record
                """)
            else:
                key = {
                    "operational": "operations", "financial": "finance", "people": "human_resources",
                }.get(domain, domain)
                cursor.execute(
                    "SELECT set_config('app.fact_grants', %s, true), set_config('app.public_only', 'false', true)",
                    [json.dumps({key: {"read": [str(node_id)]}})],
                )
                if paired:
                    cursor.execute(
                        "SELECT dataset, source_record FROM v_shared_facts ORDER BY dataset, source_record"
                    )
                    return [tuple(row) for row in cursor.fetchall()]
                cursor.execute("SELECT source_record FROM v_shared_facts ORDER BY source_record")
            return [row[0] for row in cursor.fetchall()]

    def test_out_of_scope_records_are_dropped_before_a_scoped_reader_can_see_them(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute(
                "UPDATE collector_integration SET enabled = true, target_scope = %s::jsonb WHERE integration_key = 'proxmox'",
                [json.dumps({"site": "home"})],
            )
            cursor.execute("SELECT org_node_id::text, rbac_domain FROM collector_integration WHERE integration_key = 'proxmox'")
            node_id, domain = cursor.fetchone()
        given = {}

        def proxmox_poll(credentials, settings, **kwargs):
            given["scope"] = kwargs.get("target_scope")
            return Outcome([
                Record("node_status", "home", {"name": "home"}, scope={"site": "home"}),
                Record("node_status", "guest", {"name": "guest"}, scope={"site": "guest"}),
                Record("node_status", "unscoped", {"name": "unscoped"}),
            ])

        dispatch_due(connection, now=self.now, environ={}, registry={"proxmox": SimpleNamespace(poll=proxmox_poll)})
        self.assertEqual(given["scope"], {"site": "home"})
        self.assertEqual(self._source_records(), ["home"])
        self.assertEqual(self._visible(domain, node_id), ["home"])
        self.assertEqual(self._visible(domain, "00000000-0000-0000-0000-000000000000"), [])

    def test_credential_values_are_not_stored_in_facts_or_the_cursor(self):
        token = "collector-token-value-aaa"
        password = "collector-password-bbb"
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'proxmox'")

        def proxmox_poll(credentials, settings, **kwargs):
            self.assertEqual(set(credentials.values()), {token, password})
            return Outcome([Record("node_status", token, {
                "label": password,
                "nested": {"note": token},
                "headers": [{"name": "Authorization", "value": token}, {"name": "Accept", "value": "application/json"}],
                "endpoint": f"https://user:{token}@pve.example.test/api",
                "keep": "visible",
            })], cursor={"next": token})

        dispatch_due(connection, now=self.now, environ={
            "PROXMOX_TOKEN_ID": token, "PROXMOX_TOKEN_SECRET": password,
        }, registry={"proxmox": SimpleNamespace(poll=proxmox_poll)})
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.source_record, f.payload::text, s.cursor::text, COALESCE(r.error_class, '')
                FROM facts_fact f
                JOIN facts_endpoint e ON e.id = f.endpoint_id
                JOIN collector_state s ON s.integration_key = e.integration_key
                JOIN collector_run r ON r.integration_key = e.integration_key
            """)
            stored = cursor.fetchall()
        self.assertTrue(stored)
        dumped = json.dumps(stored)
        self.assertNotIn(token, dumped)
        self.assertNotIn(password, dumped)
        payload = json.loads(stored[0][1])
        self.assertEqual(stored[0][0], "redacted")
        self.assertEqual(payload["headers"][0]["value"], {"present": True})
        self.assertEqual(payload["headers"][1]["value"], "application/json")
        self.assertEqual(payload["keep"], "visible")
        self.assertEqual(payload["endpoint"], "https://pve.example.test/api")
        self.assertEqual(json.loads(stored[0][2]), {"next": ""})

    def test_partial_coverage_records_the_missing_datasets_and_retries_until_the_bound(self):
        self._only("render", cadence=300)
        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs)
            if len(calls) <= 4:
                return Outcome([Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv", "n": len(calls)})])
            return Outcome([
                Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv", "n": len(calls)}),
                Record(render.DEPLOY_DATASET, "dep", {"createdAt": "2026-12-15T00:00:00Z", "id": "dep", "n": len(calls)}),
            ])

        registry = {"render": SimpleNamespace(poll=poll)}
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry=registry)
            event = self._open_health("render")
            self.assertEqual(event.title, "Render is Partial")
            self.assertEqual(event.subtitle, "render")
            self.assertEqual(event.detail_lines, [f"{render.DEPLOY_DATASET} (never staged)"])
            self.assertEqual(event.raised_at, self.now)
            self.assertIsNone(event.cleared_at)
            due, retries, streak, error = self._health_state("render")
            self.assertEqual((retries, streak, error), (1, 0, None))
            self.assertEqual(due, self.now + timedelta(seconds=60))

            moment = due
            for expected in (2, 3):
                cycle(connection, now=moment, environ={}, registry=registry)
                due, retries, _, _ = self._health_state("render")
                self.assertEqual(retries, expected)
                self.assertEqual(due, moment + timedelta(seconds=60))
                moment = due
            kept = self._open_health("render")
            self.assertEqual(kept.pk, event.pk)
            self.assertEqual(kept.raised_at, event.raised_at)

            cycle(connection, now=moment, environ={}, registry=registry)
            due, retries, _, _ = self._health_state("render")
            self.assertEqual(retries, 3)
            self.assertEqual(due, self.now + timedelta(seconds=300))
            self.assertEqual(len(calls), 4)
            self.assertEqual(self._open_health("render").pk, event.pk)
            cycle(connection, now=due - timedelta(seconds=6), environ={}, registry=registry)
            self.assertEqual(len(calls), 4)
            self.assertIsNone(self._open_health("render").cleared_at)
            row = next(item for item in list_capture_health() if item["key"] == "render")
            figure = next(item for item in row["figures"] if item["slug"] == "partial_retry")
            self.assertEqual(figure["value"], "Stopped at 3")
            self.assertTrue(figure["warn"])

            recovery_at = due
            cycle(connection, now=recovery_at, environ={}, registry=registry)
            due, retries, _, _ = self._health_state("render")
            self.assertEqual(retries, 0)
            self.assertEqual(due, recovery_at + timedelta(seconds=300))
        recovered = NotificationEvent.objects.get(pk=event.pk)
        self.assertIsNotNone(recovered.cleared_at)
        self.assertEqual(NotificationEvent.objects.filter(pk=event.pk).count(), 1)
        self.assertEqual(recovered.title, "Render is Partial")
        for kwargs in calls:
            self.assertFalse({"datasets", "dataset", "only"} & set(kwargs))

    def test_a_failed_poll_backs_off_on_cadence_and_does_not_retry_early(self):
        self._only("render")
        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs)
            raise PollError("HTTP_401")

        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry={"render": SimpleNamespace(poll=poll)})
            self.assertFalse(NotificationEvent.objects.filter(
                event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle="render", cleared_at__isnull=True,
            ).exists())
            due, retries, _, error = self._health_state("render")
            self.assertEqual(error, "HTTP_401")
            self.assertEqual(retries, 0)
            self.assertEqual(due, self.now + timedelta(seconds=300))
            with connection.cursor() as cursor:
                cursor.execute("SELECT backoff_until FROM collector_state WHERE integration_key = 'render'")
                self.assertEqual(cursor.fetchone()[0], due)
            cycle(connection, now=self.now + timedelta(seconds=60), environ={}, registry={"render": SimpleNamespace(poll=poll)})
            self.assertEqual(len(calls), 1)

    def test_a_diagnostic_change_keeps_the_open_row_and_recovery_clears_it(self):
        self._only("render")
        errors = iter(("HTTP_429", "HTTP_401"))

        def poll(credentials, settings, **kwargs):
            return Outcome([
                Record(render.SERVICE_DATASET, "poll", state="failed", error_class=next(errors)),
            ])

        def stamp_diagnostic(moment):
            with connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE facts_fact f SET staged_at = %s
                    FROM facts_endpoint e
                    WHERE e.id = f.endpoint_id AND e.integration_key = 'render' AND f.observed_at = %s
                """, (moment, moment))

        registry = {"render": SimpleNamespace(poll=poll)}
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry=registry, completed=lambda: self.now)
            event = self._open_health("render")
            self.assertEqual(event.title, "Render is Broken")
            self.assertEqual(event.raised_at, self.now)
            self.assertEqual(event.detail_lines, [
                f"{render.DEPLOY_DATASET} (never staged)",
                f"{render.SERVICE_DATASET} (failed, never staged: HTTP_429)",
            ])
            stamp_diagnostic(self.now)
            due, _, _, _ = self._health_state("render")

            cycle(connection, now=due, environ={}, registry=registry, completed=lambda: due)
            kept = self._open_health("render")
            self.assertEqual(kept.pk, event.pk)
            self.assertEqual(kept.raised_at, self.now)
            self.assertIsNone(kept.cleared_at)
            self.assertEqual(kept.detail_lines, [
                f"{render.DEPLOY_DATASET} (never staged)",
                f"{render.SERVICE_DATASET} (failed, never staged: HTTP_401)",
            ])
            self.assertEqual(NotificationEvent.objects.filter(
                event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle="render",
            ).count(), 1)
            self.assertFalse(LogEntry.objects.filter(summary__startswith="Cleared:").exists())

            stamp_diagnostic(due)

            def recover(credentials, settings, **kwargs):
                return Outcome([
                    Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv"}),
                    Record(render.DEPLOY_DATASET, "dep", {"createdAt": "2026-12-15T00:00:00Z", "id": "dep"}),
                ])

            recovery_at, _, _, _ = self._health_state("render")
            cycle(connection, now=recovery_at, environ={}, registry={"render": SimpleNamespace(poll=recover)})
        recovered = NotificationEvent.objects.get(pk=event.pk)
        self.assertEqual(recovered.cleared_at, recovery_at)
        self.assertEqual(recovered.raised_at, self.now)
        self.assertEqual(NotificationEvent.objects.filter(
            event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle="render",
        ).count(), 1)
        self.assertFalse(NotificationEvent.objects.filter(
            event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle="render", cleared_at__isnull=True,
        ).exists())
        self.assertEqual(LogEntry.objects.filter(summary__startswith="Cleared:").count(), 1)

    def test_stale_coverage_records_broken_without_polling_again(self):
        self._only("render", cadence=300)
        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs)
            return Outcome([
                Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv"}),
                Record(render.DEPLOY_DATASET, "dep", {"createdAt": "2026-12-15T00:00:00Z", "id": "dep"}),
            ])

        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry={"render": SimpleNamespace(poll=poll)})
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE facts_fact AS fact SET staged_at = %s
                FROM facts_endpoint AS endpoint
                WHERE endpoint.id = fact.endpoint_id AND endpoint.integration_key = 'render'
            """, [self.now])
            held = self.now + timedelta(hours=2)
            cursor.execute(
                "UPDATE collector_state SET due_at = %s WHERE integration_key = 'render'",
                [held],
            )
        later = self.now + timedelta(seconds=601)
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            self.assertFalse(cycle(
                connection, now=later, environ={}, registry={"render": SimpleNamespace(poll=poll)},
            ))
        self.assertEqual(len(calls), 1)
        event = self._open_health("render")
        self.assertEqual(event.title, "Render is Broken")
        self.assertEqual(event.raised_at, later)
        self.assertEqual(event.detail_lines, [
            f"{render.DEPLOY_DATASET} (stale)",
            f"{render.SERVICE_DATASET} (stale)",
        ])
        due, retries, _, _ = self._health_state("render")
        self.assertEqual(due, held)
        self.assertEqual(retries, 0)

    def test_collector_wakes_leave_snapshot_on_its_own_schedule(self):
        self._only("proxmox")
        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return _settled_proxmox()

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        dispatch_due(connection, now=self.now, environ={}, registry=registry)
        wake = self.now + timedelta(seconds=60)
        self.assertFalse(dispatch_due(
            connection, now=wake, environ={}, registry=registry,
            wall=ElapsedClock(wake, source=lambda: 0.0), pause=lambda seconds: None,
        ))
        self.assertEqual(calls, [self.now])
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT measured_at FROM collector_capture_stat WHERE integration_key = 'proxmox'",
            )
            snapshot = cursor.fetchone()
            self.assertTrue(snapshot is None or snapshot[0] is None)

    def test_a_polling_wake_leaves_health_figures_current_when_housekeep_cannot_run(self):
        """Polls ran, and the housekeeping lock was already held.

        An idle wake is the path that used to be the only reliable rewrite.
        This wake attempts a poll. Housekeep does not get the lock, so the
        stored snapshot stays empty until the web refresh runs.
        """
        self._only("proxmox")

        def poll(credentials, settings, **kwargs):
            return _settled_proxmox()

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        holder = connection.copy()
        holder.ensure_connection()
        try:
            with holder.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s)", (schedule.HOUSEKEEP_LOCK,))
            with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
                attempted = cycle(connection, now=self.now, environ={}, registry=registry)
            self.assertTrue(attempted)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT measured_at, captures FROM collector_capture_stat WHERE integration_key = 'proxmox'",
                )
                stored = cursor.fetchone()
            self.assertTrue(stored is None or stored[0] is None)
            stale = next(item for item in list_capture_health() if item["key"] == "proxmox")
            self.assertFalse(stale["measured"])
            self.assertTrue(refresh_if_due(connection))
            self.assertFalse(refresh_if_due(connection))
            live = next(item for item in list_capture_health() if item["key"] == "proxmox")
        finally:
            with holder.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", (schedule.HOUSEKEEP_LOCK,))
            holder.close()
        self.assertTrue(live["measured"])
        self.assertEqual(live["captures_n"], 1)
        self.assertEqual(live["records_n"], len(proxmox.DATASETS))
        self.assertEqual(live["history_n"], len(proxmox.DATASETS))

    def test_settled_empty_clears_bound_when_housekeep_is_locked(self):
        self._only("square")
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'render'")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, cadence_anchor, partial_retries)
                VALUES ('square', %s, %s, 3)
            """, (self.now, self.now - timedelta(seconds=300)))

        def poll_square(*args, **kwargs):
            return Outcome([
                Record(square.LOCATIONS_DATASET, "site", {"id": "site"}, scope={"site": "site"}, snapshot=True),
                Record(square.BANK_ACCOUNTS_DATASET, "bank", {"id": "bank"}, snapshot=True),
                *[
                    Record(dataset, "poll", {"data": []}, empty=True)
                    for dataset in square.DATASETS
                    if dataset not in {square.LOCATIONS_DATASET, square.BANK_ACCOUNTS_DATASET}
                ],
            ])

        def poll_render(*args, **kwargs):
            return Outcome([Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv"})])

        registry = {
            "square": SimpleNamespace(poll=poll_square),
            "render": SimpleNamespace(poll=poll_render),
        }
        holder = connection.copy()
        holder.ensure_connection()
        try:
            with holder.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s)", (schedule.HOUSEKEEP_LOCK,))
            self.assertTrue(cycle(connection, now=self.now, environ={}, registry=registry))
            self.assertEqual(self._health_state("square")[:2], (self.now + timedelta(seconds=300), 0))
            self.assertEqual(self._health_state("render")[:2], (self.now + timedelta(seconds=300), 0))
        finally:
            holder.close()

        # On the next idle wake, the original retry policy still pulls forward
        # the silent gap and leaves Square on its cadence.
        wake = self.now + timedelta(seconds=60)
        self.assertFalse(cycle(connection, now=wake, environ={}, registry=registry))
        self.assertEqual(self._health_state("square")[:2], (self.now + timedelta(seconds=300), 0))
        self.assertEqual(self._health_state("render")[:2], (wake + timedelta(seconds=60), 1))
        self.assertEqual(self._open_health("render").detail_lines, [f"{render.DEPLOY_DATASET} (never staged)"])

    def test_an_idle_wake_clears_health_when_the_last_integration_is_disabled(self):
        self._only("render")

        def poll(credentials, settings, **kwargs):
            return Outcome([Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv"})])

        registry = {"render": SimpleNamespace(poll=poll)}
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            dispatch_due(connection, now=self.now, environ={}, registry=registry)
            event = self._open_health("render")
            with connection.cursor() as cursor:
                cursor.execute("UPDATE collector_integration SET enabled = false WHERE integration_key = 'render'")
            wake = self.now + timedelta(minutes=1)
            self.assertFalse(dispatch_due(
                connection, now=wake, environ={}, registry=registry,
                wall=ElapsedClock(wake, source=lambda: 0.0), pause=lambda seconds: None,
            ))
        event.refresh_from_db()
        self.assertEqual(event.cleared_at, wake + timedelta(seconds=5))
        self.assertFalse(NotificationEvent.objects.filter(
            event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle="render", cleared_at__isnull=True,
        ).exists())

    def test_disabling_the_integration_clears_the_open_event(self):
        self._only("render")
        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs)
            return Outcome([Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv"})])

        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry={"render": SimpleNamespace(poll=poll)})
            event = self._open_health("render")
            with connection.cursor() as cursor:
                cursor.execute("UPDATE collector_integration SET enabled = false WHERE integration_key = 'render'")
                cursor.execute(
                    "UPDATE collector_state SET due_at = %s WHERE integration_key = 'render'",
                    [self.now - timedelta(seconds=1)],
                )
            self.assertFalse(cycle(
                connection, now=self.now, environ={}, registry={"render": SimpleNamespace(poll=poll)},
            ))
        self.assertEqual(len(calls), 1)
        event.refresh_from_db()
        self.assertEqual(event.cleared_at, self.now)
        self.assertEqual(NotificationEvent.objects.filter(pk=event.pk).count(), 1)
        _, retries, _, _ = self._health_state("render")
        self.assertEqual(retries, 1)

    def test_a_throttle_wait_is_not_shortened_when_coverage_is_partial(self):
        self._only("render")

        def poll(credentials, settings, **kwargs):
            return Outcome([Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv"})])

        registry = {"render": SimpleNamespace(poll=poll)}
        held = self.now + timedelta(seconds=900)
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry=registry)
            with connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE collector_state
                    SET due_at = %s, throttle_streak = 1, cadence_anchor = NULL, partial_retries = 0
                    WHERE integration_key = 'render'
                """, [held])
            cycle(connection, now=self.now + timedelta(seconds=60), environ={}, registry=registry)
        due, retries, streak, _ = self._health_state("render")
        self.assertEqual(due, held)
        self.assertEqual(retries, 0)
        self.assertEqual(streak, 1)
        self.assertEqual(self._open_health("render").title, "Render is Partial")

    def _open_health(self, key):
        return NotificationEvent.objects.get(
            event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle=key, cleared_at__isnull=True,
        )

    def _health_state(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT due_at, partial_retries, throttle_streak, last_error_class
                FROM collector_state WHERE integration_key = %s
            """, (key,))
            return cursor.fetchone()


def _settled_proxmox():
    return Outcome([Record(dataset, "pve", {"name": "pve", "starttime": 1797292800}) for dataset in proxmox.DATASETS])


class ConcurrentDispatchTests(RealCommitTestCase):
    def test_migration_lock_is_released_between_ticks_on_a_reused_session(self):
        result = subprocess.run(
            [sys.executable, "-c", _HUEY_COLLECTOR_SETUP + _HUEY_MIGRATION_LOCK],
            env=os.environ | {
                "AGORA_PROCESS_ROLE": "collector", "REDIS_URL": "redis://127.0.0.1:9/0",
            },
            input=json.dumps({
                key: value for key, value in connection.get_connection_params().items()
                if key in {"dbname", "user", "password", "host", "port"}
            }),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_overrunning_poll_does_not_take_the_next_mark_from_its_peers(self):
        call_command("seed_collector_config", org_node_id=World().north.pk, stdout=StringIO())
        start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        next_mark = start + timedelta(seconds=300)
        following = start + timedelta(seconds=600)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET enabled = (integration_key IN ('proxmox', 'render'))
            """)

        slow_started = threading.Event()
        fast_settled = threading.Event()
        release_slow = threading.Event()
        first_wall = ElapsedClock(start, source=lambda: 0.0)
        main_thread = threading.get_ident()
        calls = {"proxmox": [], "render": []}

        def slow(credentials, settings, **kwargs):
            calls["proxmox"].append(kwargs["now"])
            slow_started.set()
            if not release_slow.wait(15):
                raise AssertionError("the next wake did not complete while Proxmox was polling")
            first_wall.advance(306)
            return _settled_proxmox()

        def fast(credentials, settings, **kwargs):
            calls["render"].append(kwargs["now"])
            return Outcome([
                Record(render.SERVICE_DATASET, "srv", {"updatedAt": "2026-12-15T00:00:00Z", "id": "srv"}),
                Record(render.DEPLOY_DATASET, "dep", {"createdAt": "2026-12-15T00:00:00Z", "id": "dep"}),
            ])

        registry = {"proxmox": SimpleNamespace(poll=slow), "render": SimpleNamespace(poll=fast)}
        poll_lock = schedule._poll_lock

        def notify_fast_settlement(db, key, *, release=False):
            result = poll_lock(db, key, release=release)
            if key == "render" and release and threading.get_ident() != main_thread:
                fast_settled.set()
            return result

        def first_wake():
            try:
                return dispatch_due(
                    connections["default"], now=start, environ={}, wall=first_wall,
                    pause=lambda seconds: None, registry=registry,
                )
            finally:
                connections.close_all()

        def wake_at(moment):
            return dispatch_due(
                connection, now=moment, environ={}, registry=registry,
                wall=ElapsedClock(moment, source=lambda: 0.0), pause=lambda seconds: None,
            )

        with patch.object(schedule, "_poll_lock", side_effect=notify_fast_settlement):
            with ThreadPoolExecutor(max_workers=1) as pool:
                first = pool.submit(first_wake)
                try:
                    self.assertTrue(slow_started.wait(10))
                    self.assertTrue(fast_settled.wait(10))
                    self.assertFalse(first.done())
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            SELECT s.last_fire_mark, r.finished_at
                            FROM collector_state s JOIN collector_run r USING (integration_key)
                            WHERE s.integration_key = 'proxmox'
                        """)
                        self.assertEqual(cursor.fetchall(), [(start, None)])
                    self.assertTrue(wake_at(next_mark))
                    self.assertEqual(calls, {"proxmox": [start], "render": [start, next_mark]})
                    self.assertFalse(wake_at(next_mark))
                finally:
                    release_slow.set()
                self.assertTrue(first.result(timeout=10))

        wake_at(next_mark + timedelta(seconds=6))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT integration_key, last_fire_mark, due_at
                FROM collector_state WHERE integration_key IN ('proxmox', 'render')
                ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), [
                ("proxmox", start, following),
                ("render", next_mark, following),
            ])


class HealthGrantTests(SimpleTestCase):
    def test_the_collector_can_write_the_health_event_and_its_log_line(self):
        self.assertEqual(
            relation_grants("notifications_notificationevent")["agora_collector"],
            {"SELECT", "INSERT", "UPDATE"},
        )
        self.assertEqual(relation_grants("logs_logentry")["agora_collector"], {"SELECT", "INSERT", "DELETE"})
        self.assertNotIn("agora_collector", relation_grants("notifications_notificationoptin"))
        self.assertNotIn("agora_collector", relation_grants("tenancy_tenant"))


class _Transport:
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


def _plaid_handler(method, url, kwargs):
    if url.endswith("/accounts/get"):
        return 200, {
            "accounts": [
                {"account_id": "acc-home", "name": "Checking"},
                {"account_id": "acc-other", "name": "Savings"},
            ],
            "item": {"item_id": "item-home"},
        }, None
    if url.endswith("/accounts/balance/get"):
        return 200, {"accounts": [
            {"account_id": "acc-home", "balances": {"current": 1}},
            {"account_id": "acc-other", "balances": {"current": 2}},
        ]}, None
    if url.endswith("/liabilities/get"):
        return 200, {"liabilities": {
            "credit": [{"account_id": "acc-other", "aprs": [{"apr_percentage": 19.99, "apr_type": "purchase_apr"}]}],
            "mortgage": [], "student": [],
        }}, None
    if url.endswith("/transactions/sync"):
        return 200, {
            "added": [
                {"date": "2026-12-15", "transaction_id": "tx-home", "account_id": "acc-home", "amount": 1},
                {"date": "2026-12-15", "transaction_id": "tx-guest", "account_id": "acc-guest", "amount": 2},
            ],
            "modified": [],
            "removed": [{"transaction_id": "tx-old", "account_id": "acc-guest"}],
            "next_cursor": "done", "has_more": False,
        }, None
    raise AssertionError(url)


def _grafana_handler(method, url, kwargs):
    if url.endswith("/api/folders"):
        return 200, [
            {"uid": "folder-home", "title": "Americus Airport", "id": 7},
            {"uid": "folder-away", "title": "Away Airport"},
            {"uid": "G9n53gO4z", "title": "GrafanaCloud"},
            {"uid": "-L-tI0O4z", "title": "PRISM Dashboards"},
        ], None
    if url.endswith("/api/alertmanager/grafana/api/v2/silences"):
        return 200, [{
            "id": "sil-1", "status": {"state": "active"}, "comment": "night", "createdBy": "ops",
            "startsAt": "2026-12-16T00:00:00Z", "endsAt": "2026-12-17T00:00:00Z",
            "updatedAt": "2026-12-15T00:00:00Z",
            "matchers": [{"name": "airport", "value": "Americus Airport"}],
        }], None
    if url.endswith("/api/alertmanager/grafana/api/v2/alerts"):
        return 200, [{
            "fingerprint": "fp-1", "status": {"state": "active"}, "startsAt": "2026-12-15T00:00:00Z",
            "labels": {"airport": "Americus Airport"},
        }], None
    if url.endswith("/api/search"):
        return 200, [{
            "uid": "dash-1", "title": "Americus", "folderTitle": "Americus Airport",
            "folderUid": "folder-home", "url": "/d/dash-1", "type": "dash-db",
        }], None
    if "/api/dashboards/uid/" in url:
        return 200, {
            "meta": {"folderUid": "folder-home", "folderTitle": "Americus Airport"},
            "dashboard": {"uid": "dash-1", "title": "Americus", "version": 3},
        }, None
    if url.endswith("/api/annotations"):
        return 200, [{
            "id": 9, "dashboardUID": "dash-1", "text": "note", "tags": ["aid"], "time": 1797292800000,
        }], None
    if url.endswith("/api/ruler/grafana/api/v1/rules"):
        return 200, {
            "Americus Airport": [{"name": "PRISM Alerts", "rules": [
                {"grafana_alert": {"uid": "rule-1", "namespace_uid": "folder-home", "title": "LOC Offline"}},
            ]}],
            "Away Airport": [{"name": "PRISM Alerts", "rules": [
                {"grafana_alert": {"uid": "rule-away", "namespace_uid": "folder-away"}},
            ]}],
        }, None
    if url.endswith("/api/prometheus/grafana/api/v1/rules"):
        return 200, {"data": {"groups": [
            {"name": "PRISM Alerts", "file": "Americus Airport", "rules": [{"uid": "rule-1", "name": "LOC Offline"}]},
            {"name": "PRISM Alerts", "file": "Away Airport", "rules": [{"uid": "rule-away"}]},
        ]}}, None
    if "/rules/history" in url:
        return 200, {"data": {"values": []}}, None
    raise AssertionError(url)


def _square_rows(kwargs, key, home, guest):
    rows = [{"created_at": "2026-12-15T00:00:00Z", **row} for row in (home, guest)]
    location = (kwargs.get("params") or {}).get("location_id")
    if location:
        rows = [row for row in rows if row["location_id"] == location]
    return 200, {key: rows}, None


def _square_handler(method, url, kwargs):
    if url.endswith("/v2/locations"):
        return 200, {"locations": [{"id": "LOC1"}, {"id": "LOC2"}]}, None
    if url.endswith("/v2/customers/search"):
        return 200, {"customers": [{"created_at": "2026-12-15T00:00:00Z", "id": "cust-1", "email_address": "a@example.test"}], "count": 1}, None
    if url.endswith("/v2/payments"):
        return _square_rows(kwargs, "payments",
            {"id": "pay-home", "location_id": "LOC1", "amount_money": {"amount": 100, "currency": "USD"}},
            {"id": "pay-guest", "location_id": "LOC2", "amount_money": {"amount": 200, "currency": "USD"}},
        )
    if url.endswith("/v2/orders/search"):
        wanted = set(kwargs["json"]["location_ids"])
        orders = []
        if "LOC1" in wanted:
            orders.append({"created_at": "2026-12-15T00:00:00Z", "id": "ord-home", "location_id": "LOC1"})
        if "LOC2" in wanted:
            orders.append({"created_at": "2026-12-15T00:00:00Z", "id": "ord-guest", "location_id": "LOC2"})
        return 200, {"orders": orders}, None
    if url.endswith("/v2/subscriptions/search"):
        return 200, {"subscriptions": [
            {"created_at": "2026-12-15T00:00:00Z", "id": "sub-home", "location_id": "LOC1"},
            {"created_at": "2026-12-15T00:00:00Z", "id": "sub-guest", "location_id": "LOC2"},
        ]}, None
    if url.endswith("/v2/bank-accounts"):
        return 200, {"bank_accounts": [{"id": "ba-1", "account_number_suffix": "12"}]}, None
    if url.endswith("/v2/payouts"):
        return _square_rows(kwargs, "payouts",
            {"id": "po-home", "location_id": "LOC1"},
            {"id": "po-guest", "location_id": "LOC2"},
        )
    raise AssertionError(url)


def _session():
    """A second database session. Advisory locks are reentrant on the Django test connection."""
    conf = connection.settings_dict
    kwargs = {"dbname": conf["NAME"], "autocommit": True}
    if conf.get("USER"):
        kwargs["user"] = conf["USER"]
    if conf.get("PASSWORD"):
        kwargs["password"] = conf["PASSWORD"]
    if conf.get("HOST"):
        kwargs["host"] = conf["HOST"]
    if conf.get("PORT"):
        kwargs["port"] = conf["PORT"]
    return psycopg.connect(**kwargs)


class CollectorTests(SimpleTestCase):
    command = "apps.commondata.management.commands.run_collector"

    def test_collector_checks_the_login_then_starts_huey(self):
        runtime = MagicMock()
        cursor = runtime.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [("agora_collector", "agora_collector"), (16,)]
        cursor.fetchall.return_value = [("proxmox", False), ("plaid", False)]
        output = StringIO()
        with patch.dict(os.environ, {"AGORA_PROCESS_ROLE": "collector"}, clear=True), \
                patch.dict(settings.DATABASES, {"agora_collector": {}}), \
                patch(f"{self.command}.connections", {"agora_collector": runtime}), \
                patch.object(settings, "HUEY", {"name": "agora-collector"}, create=True), \
                patch(f"{self.command}.call_command") as run_huey, \
                patch(f"{self.command}.get_context") as context, \
                patch("apps.commondata.collector.schedule.cycle") as polled, \
                patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")), \
                patch.object(socket.socket, "connect_ex", side_effect=AssertionError("unexpected dial-out")):
            call_command("run_collector", stdout=output)
        run_huey.assert_called_once_with("run_huey", workers=2, worker_type="thread")
        context.return_value.Process.return_value.start.assert_called_once_with()
        polled.assert_not_called()
        self.assertEqual(cursor.execute.call_count, 3)
        self.assertEqual(runtime.close.call_count, 1)
        self.assertEqual(output.getvalue().splitlines(), ["collector started with 2 disabled integrations"])

    def test_collector_sizes_thread_workers_to_the_enabled_count_and_cap(self):
        runtime = MagicMock()
        cursor = runtime.cursor.return_value.__enter__.return_value
        with (
            patch.dict(os.environ, {"AGORA_PROCESS_ROLE": "collector"}),
            patch.dict(settings.DATABASES, {"agora_collector": {}}),
            patch(f"{self.command}.connections", {"agora_collector": runtime}),
            patch.object(settings, "HUEY", {"name": "agora-collector"}, create=True),
            patch(f"{self.command}.call_command") as run_huey,
            patch(f"{self.command}.get_context"),
        ):
            for enabled, cap, workers in ((1, 16, 2), (3, 16, 3), (18, 16, 16), (18, 4, 4)):
                with self.subTest(enabled=enabled):
                    cursor.fetchone.side_effect = [("agora_collector", "agora_collector"), (cap,)]
                    cursor.fetchall.return_value = [(str(i), i < enabled) for i in range(20)]
                    run_huey.reset_mock()
                    call_command("run_collector", stdout=StringIO())
                    run_huey.assert_called_once_with("run_huey", workers=workers, worker_type="thread")

    def test_huey_dispatch_is_collector_only_and_does_not_take_a_redis_lock(self):
        env = {
            "DJANGO_SECRET_KEY": "test-only",
            "AGORA_ISSUER": "https://agora.example.jstem.io",
            "DATABASE_URL": "postgresql://localhost/test",
            "PYTHONPATH": os.getcwd(),
            "PATH": os.environ.get("PATH", ""),
        }
        collector = subprocess.run([sys.executable, "-c", _HUEY_COLLECTOR], env=env | {
            "AGORA_PROCESS_ROLE": "collector", "REDIS_URL": "redis://127.0.0.1:9/0",
        }, capture_output=True, text=True)
        self.assertEqual(collector.returncode, 0, collector.stderr)
        self.assertIn("huey-ok", collector.stdout)
        web = subprocess.run([sys.executable, "-c", _HUEY_WEB], env=env | {
            "REDIS_URL": "redis://127.0.0.1:9/0",
        }, capture_output=True, text=True)
        self.assertEqual(web.returncode, 0, web.stderr)
        self.assertIn("web-ok", web.stdout)
        missing = subprocess.run([sys.executable, "-c", _HUEY_NEEDS_REDIS], env=env | {
            "AGORA_PROCESS_ROLE": "collector",
        }, capture_output=True, text=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("REDIS_URL", missing.stderr + missing.stdout)

    def test_worker_rejects_a_wrong_login(self):
        runtime = MagicMock()
        cursor = runtime.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("agora_collector", "agora_app")
        with patch.dict(settings.DATABASES, {"agora_collector": {}}), \
                patch(f"{self.command}.connections", {"agora_collector": runtime}):
            with self.assertRaisesMessage(CommandError, "must authenticate as agora_collector"):
                call_command("run_collector")

    def test_optional_alias_and_collector_only_settings(self):
        env = {
            "DJANGO_SECRET_KEY": "test-only",
            "AGORA_ISSUER": "https://agora.example.jstem.io",
            "DATABASE_URL": "postgresql://localhost/test",
        }
        script = (
            "from config.settings import DATABASES; "
            "print(DATABASES['default']['ENGINE'].rsplit('.', 1)[-1]); "
            "print(DATABASES.get('agora_collector', {}).get('USER'))"
        )
        for extra, expected in (
            ({}, "postgresql\nNone"),
            ({"AGORA_COLLECTOR_DATABASE_URL": "postgresql://agora_collector@localhost/test"},
             "dummy\nagora_collector"),
        ):
            test_env = env | extra
            if extra:
                del test_env["DATABASE_URL"]
            result = subprocess.check_output([sys.executable, "-c", script], env=test_env, text=True)
            self.assertEqual(result.strip(), expected)

    def test_collector_routes_are_pinned_only_when_alias_exists(self):
        router = ModuleRouter()
        for table in ("collector_integration", "collector_state", "collector_run", "facts_endpoint",
                      "facts_fact", "facts_record_current", "telemetry_measurement",
                      '"collector_secret"."oauth_token"', "registry_device_seen"):
            model = SimpleNamespace(_meta=SimpleNamespace(app_label="commondata", db_table=table))
            self.assertEqual(router.db_for_read(model), settings.AGORA_DB_ALIAS)
            with patch.dict(settings.DATABASES, {"agora_collector": {}}):
                self.assertEqual(router.db_for_read(model), "agora_collector")
                self.assertEqual(router.db_for_write(model), "agora_collector")
                self.assertFalse(router.allow_migrate("agora_collector", "commondata"))


_HUEY_COLLECTOR_SETUP = """
import os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.conf import settings
from unittest.mock import MagicMock, patch
import apps.commondata.tasks as tasks
"""

_HUEY_COLLECTOR = _HUEY_COLLECTOR_SETUP + """
from datetime import datetime, timezone
from huey.api import PeriodicTask
from huey.contrib import djhuey
from apps.commondata.collector.dispatch import DISPATCH_INTERVAL
assert "huey.contrib.djhuey" in settings.INSTALLED_APPS
assert type(djhuey.HUEY).__name__ == "RedisHuey"
assert djhuey.HUEY.immediate is False
assert isinstance(tasks.dispatch_due_polls.s(), PeriodicTask)
names = tasks.dispatch_due_polls.func.__code__.co_names
assert "dispatch_due" in names
assert "acquire_dispatch_lock" not in names and "lock_task" not in names
wake = next(task for task in djhuey.HUEY._registry.periodic_tasks if type(task).__name__ == "dispatch_due_polls")
noon = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
assert DISPATCH_INTERVAL.total_seconds() == 60
assert all(wake.validate_datetime(noon.replace(minute=minute)) for minute in range(60))
connection = MagicMock()
lock_connection = connection.copy.return_value
cursor = lock_connection.cursor.return_value.__enter__.return_value
expected = dict.fromkeys(tasks.build_migrations())
with (
    patch.object(tasks, "connections", {"agora_collector": connection}),
    patch.object(tasks, "MigrationRecorder") as recorder,
    patch.object(tasks, "dispatch_due") as dispatch,
):
    cursor.fetchone.return_value = (False,)
    tasks.dispatch_due_polls.func()
    cursor.execute.assert_called_once_with("SELECT pg_try_advisory_xact_lock_shared(118, 1)")
    recorder.assert_not_called()
    dispatch.assert_not_called()
    connection.close.assert_called_once()

    cursor.fetchone.return_value = (True,)
    applied = recorder.return_value.applied_migrations
    applied.return_value = expected | {("commondata", "future_migration"): None}
    tasks.dispatch_due_polls.func()
    dispatch.assert_not_called()
    assert connection.close.call_count == 2
    assert lock_connection.close.call_count == 2

    applied.return_value = expected
    dispatch.side_effect = RuntimeError("dispatch failed")
    try:
        tasks.dispatch_due_polls.func()
    except RuntimeError as exc:
        assert str(exc) == "dispatch failed"
    else:
        raise AssertionError("dispatch error did not propagate")
    dispatch.assert_called_once()
    assert connection.close.call_count == 3
    assert lock_connection.close.call_count == 3
print("huey-ok")
"""

_HUEY_MIGRATION_LOCK = """
import json
import sys
from itertools import cycle

import psycopg

params = json.load(sys.stdin)
connection = MagicMock()
expected = dict.fromkeys(tasks.build_migrations())
# Model a transaction pool with real PostgreSQL backends: autocommit
# statements can rotate between backends, while a transaction stays pinned.
with (
    psycopg.connect(**params, autocommit=True) as collector,
    psycopg.connect(**params, autocommit=True) as another_backend,
    psycopg.connect(**params, autocommit=True) as migrate,
    patch.object(tasks, "connections", {"agora_collector": connection}),
    patch.object(tasks, "MigrationRecorder") as recorder,
    patch.object(tasks, "dispatch_due") as dispatch,
    patch.object(tasks, "LOGGER") as logger,
):
    recorder.return_value.applied_migrations.return_value = expected
    connection.copy.return_value.connection = collector
    connection.copy.return_value.cursor.side_effect = collector.cursor
    cursor = connection.cursor.return_value.__enter__.return_value
    backends = cycle((collector, another_backend))

    def execute_autocommit(sql):
        with next(backends).cursor() as backend_cursor:
            backend_cursor.execute(sql)
            cursor.fetchone.return_value = backend_cursor.fetchone()

    cursor.execute.side_effect = execute_autocommit

    def check_shared_lock(*args, **kwargs):
        assert not migrate.execute("SELECT pg_try_advisory_lock(118, 1)").fetchone()[0]

    dispatch.side_effect = check_shared_lock
    migrate.execute("SET lock_timeout = '1s'")
    for tick in range(2):
        tasks.dispatch_due_polls.s().execute()
        assert dispatch.call_count == tick + 1
        migrate.execute("SELECT pg_advisory_lock(118, 1)")
        try:
            tasks.dispatch_due_polls.s().execute()
            assert dispatch.call_count == tick + 1
            logger.info.assert_called_with(
                "collector wake deferred while database maintenance holds the migration lock"
            )
        finally:
            assert migrate.execute("SELECT pg_advisory_unlock(118, 1)").fetchone()[0]
"""


_HUEY_WEB = """
import os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.pop("AGORA_PROCESS_ROLE", None)
import django
django.setup()
from django.conf import settings
assert "huey" not in sys.modules
assert "huey.contrib.djhuey" not in sys.modules
assert not hasattr(settings, "HUEY")
print("web-ok")
"""

_HUEY_NEEDS_REDIS = """
import os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.pop("REDIS_URL", None)
import django
django.setup()
"""
