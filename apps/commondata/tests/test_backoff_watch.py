"""Backoff incident filing through the collector health cycle."""

import os
from datetime import timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from apps.commondata.collector.conformance_issues import CREDENTIAL_ENV, IssueSink
from apps.commondata.collector.schedule import housekeep
from apps.commondata.tests.test_conformance import IssueFixture, NOW
from config.testkit import World


class BackoffWatchTests(TestCase):
    def setUp(self):
        call_command("seed_collector_config", org_node_id=World().north.pk, verbosity=0)
        self.now = NOW
        self.issues = IssueFixture()

    def state(self, failures, *, backoff=None, enabled=True, success=None):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE public.collector_integration SET enabled = %s
                WHERE integration_key = 'homeassistant'
            """, (enabled,))
            cursor.execute("""
                INSERT INTO public.collector_state
                    (integration_key, consecutive_failures, last_error_class, backoff_until, last_success_at)
                VALUES ('homeassistant', %s, %s, %s, %s)
                ON CONFLICT (integration_key) DO UPDATE SET
                    consecutive_failures = EXCLUDED.consecutive_failures,
                    last_error_class = EXCLUDED.last_error_class,
                    backoff_until = EXCLUDED.backoff_until,
                    last_success_at = COALESCE(EXCLUDED.last_success_at, collector_state.last_success_at)
            """, (failures, "HTTP_400" if failures else None, backoff, success))

    def recover(self):
        self.now += timedelta(minutes=1)
        self.state(0, success=self.now)
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.collector_run (integration_key, started_at, finished_at, outcome)
                VALUES ('homeassistant', %s, %s, 'settled') RETURNING id
            """, (self.now, self.now))
            return cursor.fetchone()[0]

    def health_cycle(self, *, role="collector", credential="fixture"):
        sink = IssueSink("fixture", transport=self.issues)
        with patch.dict(os.environ, {"AGORA_PROCESS_ROLE": role, CREDENTIAL_ENV: credential}), \
                patch("apps.commondata.collector.backoff_watch.IssueSink", return_value=sink), \
                patch("apps.commondata.collector.conformance.run"):
            housekeep(connection, self.now)

    def test_backoff_files_once_and_recovery_allows_a_new_incident(self):
        self.recover()
        expiry = self.now + timedelta(minutes=5)
        self.state(1, backoff=expiry)
        self.health_cycle()
        original = self.issues.issues[1]["body"]
        for fact in ("homeassistant", "HTTP_400", "Consecutive failures: 1", self.now.isoformat(), expiry.isoformat()):
            self.assertIn(fact, original)

        self.now = expiry
        self.state(3)
        self.health_cycle()
        self.assertEqual([method for method, _ in self.issues.writes], ["POST"])

        recovery = self.recover()
        # A separate streak can be in progress by the next health cycle.
        self.state(2)
        self.health_cycle()
        closed = self.issues.issues[1]
        self.assertEqual(closed["state"], "closed")
        self.assertTrue(closed["body"].startswith(original))
        self.assertIn(f"Recovered at {self.now.isoformat()}", closed["body"])
        self.assertIn(f"successful collector run #{recovery}", closed["body"])
        self.assertEqual(self.issues.issues[2]["state"], "open")
        self.assertEqual([method for method, _ in self.issues.writes], ["POST", "PATCH", "POST"])

    def test_transient_failure_disabled_integration_and_unconfigured_collectors_are_quiet(self):
        self.state(1)
        self.health_cycle()
        self.recover()
        self.health_cycle()
        self.state(2, enabled=False)
        self.health_cycle()
        self.state(2)
        self.health_cycle(role="web")
        self.health_cycle(credential="")
        self.assertEqual(self.issues.writes, [])

    def test_lost_create_response_is_reconciled_even_after_recovery(self):
        self.state(2)
        self.issues.disconnect_after_create = True
        self.health_cycle()
        self.recover()
        self.health_cycle()
        self.assertEqual([method for method, _ in self.issues.writes], ["POST", "PATCH"])
        self.assertEqual(self.issues.issues[1]["state"], "closed")
