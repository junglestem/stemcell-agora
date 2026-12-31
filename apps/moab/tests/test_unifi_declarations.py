"""UniFi declarations follow the staged shapes measured by audit #770."""
from django.test import SimpleTestCase

from apps.moab.read_models.exposure import EXCLUSIONS, exposure_problems
from apps.moab.read_models.staged import (
    PROJECTIONS, _UNIFI_REPORT_ROLLUP, _UNIFI_REPORT_SERIES, _fields, _payload_rows, _value,
)


def _compose(dataset, payload):
    spec = next(spec for _name, (found, spec) in PROJECTIONS["unifi_home"].items() if found == dataset)
    fields = tuple(_fields(spec))
    composed = []
    for row in _payload_rows("unifi_home", dataset, "record", payload, None):
        composed.append({field.name: _value(row, path, field.type) for field, path in fields})
    return composed


class UniFiDeclarationTests(SimpleTestCase):
    def test_representative_payloads_compose_to_the_declared_fields(self):
        cases = {
            "client": (
                {"_id": "c1", "name": "Laptop", "is_wired": False, "is_guest": True},
                {"id": "c1", "name": "Laptop", "is_wired": False, "is_guest": True},
            ),
            "self": (
                {"admin_id": "admin-1", "device_id": "console-1", "name": "Owner", "email": "owner@example.test"},
                {"id": "admin-1", "name": "Owner", "email": "owner@example.test"},
            ),
            "stat_device-basic": (
                {"mac": "aa:bb:cc:dd:ee:ff", "name": "Hall", "model": "U7PG2", "state": 1, "type": "uap"},
                {"id": "aa:bb:cc:dd:ee:ff", "name": "Hall", "model": "U7PG2", "state": "online", "type": "uap"},
            ),
            "stat_rogueap": (
                {"essid": "Neighbor", "channel": "6", "radio_name": "wifi1"},
                {"ssid": "Neighbor", "channel": 6},
            ),
            "stat_current-channel": (
                {"code": "840", "name": "United States", "channels_ng": [1, 6, 11]},
                {"code": "840", "name": "United States"},
            ),
            "stat_dashboard": (
                {"time": 1735689600000},
                {"time": 1735689600000},
            ),
            "stat_fwupdate_latest-version": (
                {
                    "latest": "9.1.120",
                    "download_link": "https://fw-download.ubnt.com/example.bin",
                    "has_upgradable_controller": False,
                },
                {
                    "latest": "9.1.120",
                    "download_link": "https://fw-download.ubnt.com/example.bin",
                    "has_upgradable_controller": False,
                },
            ),
        }
        rollup = {"o": "ap", "oid": "ap-1", "site": "default"}
        for period in ("5minutes", "hourly", "daily", "monthly"):
            for suffix in ("ap", "gw", "site"):
                cases[f"stat_report_{period}.{suffix}"] = (
                    rollup, {"object": "ap", "object_id": "ap-1", "site": "default"},
                )
        for dataset, (payload, expected) in cases.items():
            with self.subTest(dataset=dataset):
                self.assertEqual(_compose(dataset, payload), [expected])

    def test_user_reports_keep_the_series_declaration(self):
        reports = {
            dataset: spec
            for _name, (dataset, spec) in PROJECTIONS["unifi_home"].items()
            if dataset.startswith("stat_report_") and dataset.rsplit(".", 1)[-1] in {"ap", "gw", "site", "user"}
        }
        for dataset, spec in reports.items():
            suffix = dataset.rsplit(".", 1)[-1]
            self.assertEqual(spec, _UNIFI_REPORT_SERIES if suffix == "user" else _UNIFI_REPORT_ROLLUP)

    def test_empty_dpi_objects_stay_out_of_the_composer(self):
        held = {dataset for key, dataset in EXCLUSIONS if key == "unifi_home"}
        self.assertEqual(held, {"stat_dpi", "stat_sitedpi"})
        projected = {dataset for _name, (dataset, _spec) in PROJECTIONS["unifi_home"].items()}
        self.assertTrue(held.isdisjoint(projected))
        self.assertEqual(exposure_problems(), [])
