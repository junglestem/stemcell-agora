"""Production-volume capture evaluation (#469).

A fixture of a few rows is what let the #462 defect through. UniFi's shadow pass
compares a wide device payload and a high-churn snapshot set in the same batch.
stat_event stays append-only in the poller; stat_rogueap is the high-churn set
that is actually compared. These tests run that shape: device rows at the
measured width, and thousands of rogue-AP rows.
"""
import gc
import json
import weakref
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from apps.commondata.capture_health import set_capture_mode
from apps.commondata.collector.capture import BURN_IN, COMPARE_SLICE, MASS_APPEND_MINIMUM
from apps.commondata.collector.stage import Record, stage_records
from apps.logs import services as logs
from config.testkit import World

# Above the comparison slice, so a pass that loads one dataset whole fails.
WIDE = 80
CHURN = 2000
# Device rows on this deployment average about 21 KB. Stay in that class.
WIDE_BYTES = 20_000
# Eight changed device rows are under the mass-append minimum. 1599 of 2000
# rogue rows are under the 80% line. Folded together they cross it.
MASS_WIDE = 8
MASS_CHURN_CHANGED = 1599


def _nbytes(payload):
    return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())


def device_payload(index, *, changed=False, extra=False):
    radios = []
    for band in range(3):
        radios.append({
            "radio": ("ng", "na", "6e")[band],
            "channel": (6, 36, 37)[band],
            "ht": 160,
            "tx_power": 20,
            "sta_table": [
                {
                    "mac": f"{index:04x}{band:02x}{n:02x}aabbccddeeff"[:17],
                    "rssi": -35 - (n % 45),
                    "rx_bytes": n * 250000 + index,
                    "tx_bytes": n * 125000 + index,
                    "ip": f"10.{band}.{index % 200}.{n}",
                    "hostname": f"host-{index}-{band}-{n}.junglestem.lan",
                    "uptime": 500000 + n,
                    "idle": n % 20,
                }
                for n in range(50)
            ],
        })
    payload = {
        "mac": f"aa:bb:cc:{index // 256:02x}:{index % 256:02x}:01",
        "model": "U6-Enterprise",
        "name": f"ap-{index}",
        "ip": f"10.0.{index // 256}.{index % 256}",
        "version": "6.6.77",
        "radio_table": radios,
        "port_table": [
            {
                "port_idx": port, "name": f"Port {port}", "speed": 1000, "up": True,
                "rx_bytes": port * 10**8 + index, "tx_bytes": port * 10**7 + index,
                "poe_enable": port < 8, "media": "GE",
            }
            for port in range(16)
        ],
        "stat": {"bytes": index, "rx_bytes": index * 1000, "tx_bytes": index * 800, "uptime": 10**7},
        "sys_stats": {"loadavg_1": 0.2, "mem_used": 900000 if changed else 200000, "mem_total": 500000},
    }
    if extra:
        payload["uplink"] = {"type": "wire"}
    return payload


def rogue_payload(index, *, changed=False):
    return {
        "bssid": f"02:00:{(index // 65536) % 256:02x}:{(index // 256) % 256:02x}:{index % 256:02x}:00",
        "ssid": "neighbor-net",
        "channel": 1 + (index % 11),
        "rssi": -70 if changed else -40,
        "ap_mac": "aa:bb:cc:00:00:01",
        "oui": "Fixture",
        "report": "r" * 380,
    }


def batch(wide, churn, *, wide_changed=0, churn_changed=0, extra=False):
    """Churn rows first, so a later device shape change is a second endpoint."""
    records = [
        Record("stat_rogueap", f"rogue-{index}", rogue_payload(index, changed=index < churn_changed), snapshot=True)
        for index in range(churn)
    ]
    records.extend(
        Record(
            "device", f"device-{index}",
            device_payload(index, changed=index < wide_changed, extra=extra and index == 0),
            snapshot=True,
        )
        for index in range(wide)
    )
    return records


class PriorLoads:
    """Records each prior-payload query. Staging's hash update is a different statement."""

    def __init__(self, cursor):
        self.cursor = cursor
        self.loads = []

    def execute(self, sql, params=None):
        text = sql if isinstance(sql, str) else ""
        if "f.payload::text" in text and "c.source_record = ANY" in text and params is not None:
            endpoint, sources = params
            self.loads.append((endpoint, list(sources)))
        return self.cursor.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self.cursor, name)


class SegmentedEvaluationTests(TestCase):
    def setUp(self):
        self.world = World()
        self.now = datetime(2026, 12, 25, 8, tzinfo=timezone.utc)
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET enabled = true WHERE integration_key = 'homeassistant'
            """)
            cursor.execute("""
                SELECT org_node_id::text, rbac_domain, public, target_scope, settings
                FROM collector_integration WHERE integration_key = 'homeassistant'
            """)
            org_node_id, domain, public, target_scope, settings = cursor.fetchone()
        if isinstance(target_scope, str):
            target_scope = json.loads(target_scope)
        if isinstance(settings, str):
            settings = json.loads(settings)
        self.integration = {
            "key": "homeassistant", "org_node_id": org_node_id, "rbac_domain": domain,
            "public": bool(public), "target_scope": target_scope or {}, "settings": settings or {},
        }

    def stage(self, records, watch=None):
        when = self.now
        with connection.cursor() as db:
            target = db
            if watch is not None:
                watch.cursor = db
                target = watch
            stage_records(target, self.integration, records, when)
        self.now += timedelta(minutes=6)
        return when

    def evidence(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_evidence FROM collector_integration WHERE integration_key = 'homeassistant'
            """)
            raw = cursor.fetchone()[0]
        return json.loads(raw) if isinstance(raw, str) else raw

    def mode(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned FROM collector_integration
                WHERE integration_key = 'homeassistant'
            """)
            return cursor.fetchone()

    def markers(self, when):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT endpoint.dataset, fact.marker, count(*)
                FROM facts_fact fact
                JOIN facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = 'homeassistant' AND fact.observed_at = %s
                GROUP BY endpoint.dataset, fact.marker
                ORDER BY 1, 2
            """, (when,))
            return cursor.fetchall()

    def datasets(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT id, dataset FROM facts_endpoint
                WHERE integration_key = 'homeassistant' AND dataset = ANY(%s)
            """, (["device", "stat_rogueap"],))
            return {dataset: endpoint for endpoint, dataset in cursor.fetchall()}

    def arm_on(self, records):
        """Leave capture on, unpinned, and past burn-in, with shapes learned from ``records``."""
        # Stamp the manual switch before the cycles so the worker's later audit is the newest.
        with patch("apps.commondata.capture_health.utcnow", return_value=self.now - timedelta(seconds=1)):
            set_capture_mode(
                actor=self.world.olive, integration_key="homeassistant", mode="on", hold="pinned", reason="Test.",
            )
            set_capture_mode(
                actor=self.world.olive, integration_key="homeassistant", mode="on", hold="automatic", reason="Test.",
            )
        self.stage(records)
        self.stage(records)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET capture_evidence = jsonb_set(capture_evidence, '{samples}', %s::jsonb)
                WHERE integration_key = 'homeassistant'
            """, (str(BURN_IN),))
        self.assertEqual(self.evidence()["samples"], BURN_IN)
        self.assertEqual(self.mode(), ("on", False))

    def test_shadow_comparison_holds_one_slice_of_a_wide_and_a_high_churn_dataset(self):
        records = batch(WIDE, CHURN)
        self.assertGreaterEqual(_nbytes(records[-1].payload), WIDE_BYTES)
        self.assertGreater(WIDE_BYTES, 8 * 1024)
        rogue_bytes = _nbytes(records[0].payload)
        self.assertGreaterEqual(rogue_bytes, 400)
        self.assertLess(rogue_bytes, 800)
        self.assertLessEqual(COMPARE_SLICE, 64)
        self.assertGreater(WIDE, COMPARE_SLICE)
        self.assertGreater(CHURN, COMPARE_SLICE)

        # An off cycle does not store payload hashes. Shadow, which is where
        # unifi_home actually runs, stores them and compares on the next pass.
        with patch("apps.commondata.capture_health.utcnow", return_value=self.now - timedelta(seconds=1)):
            set_capture_mode(
                actor=self.world.olive, integration_key="homeassistant", mode="shadow", hold="pinned", reason="Test.",
            )
            set_capture_mode(
                actor=self.world.olive, integration_key="homeassistant", mode="shadow", hold="automatic", reason="Test.",
            )
        self.stage(records)
        self.assertEqual(self.mode(), ("shadow", False))
        resident = {"current": 0, "peak": 0}
        refs = []
        original_loads = json.loads

        def on_release(_ref):
            resident["current"] -= 1

        def loads(text, *args, **kwargs):
            value = original_loads(text, *args, **kwargs)
            if isinstance(value, dict) and ("radio_table" in value or "bssid" in value):
                wrapped = _Payload(value)
                resident["current"] += 1
                resident["peak"] = max(resident["peak"], resident["current"])
                refs.append(weakref.ref(wrapped, on_release))
                return wrapped
            return value

        watcher = PriorLoads(None)
        with patch("apps.commondata.collector.capture.json.loads", loads):
            when = self.stage(records, watch=watcher)
        gc.collect()
        self.assertEqual(resident["current"], 0)
        self.assertEqual(resident["peak"], COMPARE_SLICE)
        self.assertGreaterEqual(len(refs), WIDE + CHURN)

        by_dataset = defaultdict(list)
        names = self.datasets()
        id_to_name = {endpoint: dataset for dataset, endpoint in names.items()}
        for endpoint, sources in watcher.loads:
            self.assertLessEqual(len(sources), COMPARE_SLICE)
            self.assertGreater(len(sources), 0)
            by_dataset[id_to_name[endpoint]].extend(sources)
        self.assertEqual(set(by_dataset), {"device", "stat_rogueap"})
        self.assertEqual(len(by_dataset["device"]), WIDE)
        self.assertEqual(len(set(by_dataset["device"])), WIDE)
        self.assertEqual(len(by_dataset["stat_rogueap"]), CHURN)
        self.assertEqual(len(set(by_dataset["stat_rogueap"])), CHURN)
        rogue_queries = [sources for endpoint, sources in watcher.loads if id_to_name[endpoint] == "stat_rogueap"]
        device_queries = [sources for endpoint, sources in watcher.loads if id_to_name[endpoint] == "device"]
        self.assertGreater(len(rogue_queries), 1)
        self.assertGreater(len(device_queries), 1)

        stored = self.evidence()
        self.assertEqual(stored["samples"], 1)
        self.assertEqual(stored["matches"], WIDE + CHURN)
        self.assertEqual(stored["false"], 0)
        self.assertEqual(self.markers(when), [("device", "", WIDE), ("stat_rogueap", "", CHURN)])

    def test_a_later_dataset_shape_change_appends_the_earlier_dataset_too(self):
        records = batch(WIDE, CHURN)
        self.arm_on(records)
        ditto_at = self.stage(records)
        self.assertEqual(self.markers(ditto_at), [("device", "ditto", WIDE), ("stat_rogueap", "ditto", CHURN)])

        # The new key is on a device row, and device is the second endpoint in the batch.
        changed = batch(WIDE, CHURN, extra=True)
        changed_at = self.stage(changed)
        self.assertEqual(self.markers(changed_at), [("device", "", WIDE), ("stat_rogueap", "", CHURN)])
        self.assertEqual(self.mode(), ("shadow", False))
        self.assertEqual(
            logs.capture_audit_entries(self.world.olive, self.world.acme)[0].detail["reason"],
            "Record shape changed.",
        )

    def test_mass_append_uses_the_folded_counters(self):
        self.assertLess(MASS_WIDE, MASS_APPEND_MINIMUM)
        self.assertLess(5 * MASS_CHURN_CHANGED, 4 * CHURN)
        folded_full = MASS_WIDE + MASS_CHURN_CHANGED
        folded = MASS_WIDE + CHURN
        self.assertGreaterEqual(folded, MASS_APPEND_MINIMUM)
        self.assertGreaterEqual(5 * folded_full, 4 * folded)

        records = batch(MASS_WIDE, CHURN)
        self.assertGreaterEqual(_nbytes(records[-1].payload), WIDE_BYTES)
        self.arm_on(records)
        changed = batch(MASS_WIDE, CHURN, wide_changed=MASS_WIDE, churn_changed=MASS_CHURN_CHANGED)
        changed_at = self.stage(changed)
        self.assertEqual(self.mode(), ("shadow", False))
        self.assertEqual(
            logs.capture_audit_entries(self.world.olive, self.world.acme)[0].detail["reason"],
            "Mass append detected.",
        )
        self.assertEqual(
            self.markers(changed_at), [("device", "", MASS_WIDE), ("stat_rogueap", "", CHURN)],
        )
        evaluation = next(
            entry.detail for entry in logs.recent(self.world.olive, self.world.acme, now=self.now)
            if entry.detail.get("mass_append")
        )
        self.assertEqual(evaluation["compared"], folded)
        self.assertEqual(evaluation["full"], folded_full)
        self.assertEqual(evaluation["verified_dittos"], CHURN - MASS_CHURN_CHANGED)


class _Payload(dict):
    """A dict that can be weak-referenced, so the test can see a prior released."""
