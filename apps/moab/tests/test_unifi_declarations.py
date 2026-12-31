"""UniFi declarations follow the staged shapes of the typed reads."""
from django.test import SimpleTestCase

from apps.commondata.collector.pollers.unifi_home import _detail_rows
from apps.commondata.tests.unifi_typed_fixtures import (
    DPI_PROMISED, DPI_RESPONSE, REPORT_PERIODS, REPORT_PROMISED, REPORT_SERIES_SCOPES,
    SITEDPI_RESPONSE, report_response,
)
from apps.moab.read_models.exposure import EXCLUSIONS, exposure_problems, withholds_empty_object
from apps.moab.read_models.staged import (
    PROJECTIONS, SURFACES, _UNIFI_REPORT_SERIES, _UNIFI_TYPED_DETAIL, _fields, _payload_rows, _value,
)


def _compose(dataset, payload):
    spec = next(spec for _name, (found, spec) in PROJECTIONS["unifi_home"].items() if found == dataset)
    fields = tuple(_fields(spec))
    composed = []
    for row in _payload_rows("unifi_home", dataset, "record", payload, None):
        composed.append({field.name: _value(row, path, field.type) for field, path in fields})
    return composed


def _spec(dataset):
    return next(spec for _name, (found, spec) in PROJECTIONS["unifi_home"].items() if found == dataset)


def _paths(dataset):
    return {path for _field, path in _fields(_spec(dataset))}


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
            "stat_dpi": (
                _detail_rows(DPI_RESPONSE["data"])[0],
                {"category": "4", "application": "7", "tx_bytes": 500.0, "rx_bytes": 1500.0},
            ),
            "stat_sitedpi": (
                _detail_rows(SITEDPI_RESPONSE["data"])[0],
                {"category": "5", "application": "123", "tx_bytes": 4096.0, "rx_bytes": 8192.0},
            ),
        }
        series = report_response("ap")["data"][0]
        composed_series = {"time": 1735689600000, "bytes": 9000.0, "tx_bytes": 3000.0, "rx_bytes": 6000.0}
        for period in REPORT_PERIODS:
            for suffix in REPORT_SERIES_SCOPES:
                cases[f"stat_report_{period}.{suffix}"] = (series, composed_series)
        for dataset, (payload, expected) in cases.items():
            with self.subTest(dataset=dataset):
                self.assertEqual(_compose(dataset, payload), [expected])

    def test_report_declarations_are_the_byte_series(self):
        reports = {
            dataset: spec
            for _name, (dataset, spec) in PROJECTIONS["unifi_home"].items()
            if dataset.startswith("stat_report_") and dataset.rsplit(".", 1)[-1] in {"ap", "gw", "site", "user"}
        }
        self.assertEqual(len(reports), 16)
        for dataset, spec in reports.items():
            self.assertEqual(spec, _UNIFI_REPORT_SERIES, dataset)

    def test_typed_read_fields_match_the_live_shaped_rows(self):
        """Every declared field is on the fixture, and every promised fixture field is declared."""
        staged = {
            "stat_dpi": _detail_rows(DPI_RESPONSE["data"]),
            "stat_sitedpi": _detail_rows(SITEDPI_RESPONSE["data"]),
        }
        for period in REPORT_PERIODS:
            for scope in REPORT_SERIES_SCOPES:
                staged[f"stat_report_{period}.{scope}"] = report_response(scope)["data"]
        for dataset, rows in staged.items():
            promised = set(DPI_PROMISED if dataset in {"stat_dpi", "stat_sitedpi"} else REPORT_PROMISED)
            declared = _paths(dataset)
            self.assertTrue(rows, dataset)
            self.assertTrue(promised <= declared, dataset)
            for row in rows:
                with self.subTest(dataset=dataset):
                    self.assertTrue(declared <= set(row), dataset)
                    self.assertTrue((promised & set(row)) <= declared, dataset)

    def test_empty_object_stays_withheld_and_real_dpi_is_in_the_schema(self):
        self.assertTrue(withholds_empty_object({}))
        for row in _detail_rows(DPI_RESPONSE["data"]) + _detail_rows(SITEDPI_RESPONSE["data"]):
            self.assertFalse(withholds_empty_object(row))
        held = {dataset for key, dataset in EXCLUSIONS if key == "unifi_home"}
        self.assertEqual(held, set())
        exposed = {dataset for _name, (dataset, _spec) in SURFACES["unifi_home"].items()}
        self.assertIn("stat_dpi", exposed)
        self.assertIn("stat_sitedpi", exposed)
        self.assertTrue(held.isdisjoint(exposed))
        self.assertEqual(exposure_problems(), [])

    def test_typed_detail_page_is_dpi_and_the_twelve_reports(self):
        """Client reports stay on GET, so a bare identity row there is not this filter."""
        expected = {"stat_dpi", "stat_sitedpi"}
        for period in REPORT_PERIODS:
            for scope in REPORT_SERIES_SCOPES:
                expected.add(f"stat_report_{period}.{scope}")
        self.assertEqual(_UNIFI_TYPED_DETAIL, expected)
        self.assertNotIn("stat_report_hourly.user", _UNIFI_TYPED_DETAIL)
