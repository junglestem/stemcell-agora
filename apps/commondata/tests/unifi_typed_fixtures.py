"""Live-shaped UniFi controller bodies for the typed DPI and report reads.

``stat/sitedpi`` and ``stat/dpi`` answer ``POST {"type": "by_app"}`` with a table
whose ``by_app`` rows carry ``cat``, ``app``, ``tx_bytes``, and ``rx_bytes``
(the ``list_dpi_stats_filtered`` family; a client table also carries ``mac``).
``POST /stat/report/<interval>.<scope>`` with ``attrs`` of ``time``, ``bytes``,
``tx_bytes``, and ``rx_bytes`` answers with that series on the row. These
bodies are the controller's shape. This seat does not call the live controller.
"""

DPI_RESPONSE = {
    "meta": {"rc": "ok"},
    "data": [{
        "mac": "aa:bb:cc:dd:ee:ff",
        "by_app": [{
            "cat": 4,
            "app": 7,
            "tx_bytes": 500,
            "rx_bytes": 1500,
            "tx_packets": 3,
            "rx_packets": 9,
        }],
    }],
}

SITEDPI_RESPONSE = {
    "meta": {"rc": "ok"},
    "data": [{
        "last_updated": 1735689600,
        "by_app": [
            {
                "cat": 5,
                "app": 123,
                "tx_bytes": 4096,
                "rx_bytes": 8192,
                "tx_packets": 12,
                "rx_packets": 20,
            },
            {
                "cat": 8,
                "app": 40,
                "tx_bytes": 100,
                "rx_bytes": 250,
                "tx_packets": 1,
                "rx_packets": 2,
            },
        ],
    }],
}

# Fields the original declarations promised. A typed read that returns them
# must declare each one, and must not declare a field the row does not carry.
DPI_PROMISED = ("cat", "app", "tx_bytes", "rx_bytes")
REPORT_PROMISED = ("time", "bytes", "tx_bytes", "rx_bytes")
REPORT_SERIES_SCOPES = ("ap", "gw", "site")
REPORT_PERIODS = ("5minutes", "hourly", "daily", "monthly")


def report_response(scope):
    """One series row for ``/stat/report/<interval>.<scope>``, plus the rollup identity."""
    return {
        "meta": {"rc": "ok"},
        "data": [{
            "o": scope,
            "oid": "obj-1",
            "site": "default",
            "time": 1735689600000,
            "bytes": 9000,
            "tx_bytes": 3000,
            "rx_bytes": 6000,
        }],
    }
