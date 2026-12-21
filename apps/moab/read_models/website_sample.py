"""The watched websites' canonical sample (#362, WS1): per entity, rows in exactly the shape `integration.read` returns from what `poll_health` stages, with invented values. It is the other half of the shape contract beside
`integration.SCHEMA`: the model is shown the first row of each entity so a visual binds to fields the staged rows really have, and `apps.integrations.contract` (CI) holds the sample to the schema and to what the poller
actually writes. An empty field stays None, as it is staged (a site that did not answer has no status code; a failing level is empty when every level is up)."""

SAMPLE = {
    "dns_status": (
        {"site": "example-shop.test", "state": "up", "latency_ms": 6, "detail": "resolves to 1 address(es)"},
    ),
    "tls_status": (
        {"site": "example-shop.test", "state": "up", "latency_ms": 37,
         "detail": "certificate valid for 45 more days", "cert_days_left": 45},
    ),
    "app_status": (
        {"site": "example-shop.test", "state": "up", "latency_ms": None,
         "detail": "HTML page returned", "content_length": 1200},
    ),
    "http_status": (
        {"site": "example-shop.test", "state": "up", "up": True, "responding": True, "latency_ms": 120, "detail": "status 200", "status_code": 200},
        {"site": "example-blog.test", "state": "responding", "up": False, "responding": True, "latency_ms": 90, "detail": "answered with status 503", "status_code": 503},
        {"site": "example-docs.test", "state": "down", "up": False, "responding": False, "latency_ms": 5000, "detail": "no response (ConnectTimeout)", "status_code": None},
    ),
    "verdict": (
        {
            "site": "example-blog.test", "state": "responding", "failing_level": "http", "latency_ms": 90, "disagreement": False,
            "dns_state": "up", "tls_state": "up", "http_state": "responding", "app_state": "responding",
        },
        {
            "site": "example-shop.test", "state": "up", "failing_level": None, "latency_ms": 120, "disagreement": False,
            "dns_state": "up", "tls_state": "up", "http_state": "up", "app_state": "up",
        },
    ),
    "http_latency": (
        {"site": "example-shop.test", "latency_ms": 120},
        {"site": "example-blog.test", "latency_ms": 90},
    ),
    "http_latency_history": (
        {"site": "example-shop.test", "observed_at": "2026-12-10T14:00:00+00:00", "latency_ms": 118, "state": "up"},
        {"site": "example-shop.test", "observed_at": "2026-12-10T14:05:00+00:00", "latency_ms": 131, "state": "up"},
        {"site": "example-shop.test", "observed_at": "2026-12-10T14:10:00+00:00", "latency_ms": None, "state": "unknown"},
    ),
}
