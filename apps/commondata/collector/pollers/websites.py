"""Probe the configured public sites. A down or inconclusive verdict is retried once, after every site has been tried; both observations are retained.

Pending and transient fact states are not used: ``facts_fact`` allows settled or failed. Latency stays
on the http fact. The probe does not write the telemetry hypertable.

A live attempt is one new HTTPS connection: TCP, a stdlib TLS handshake with SNI, then the GET.
The socket is closed before the next host or the retry. The probe does not use requests, so a
process-wide proxy, connection pool, or urllib3 SSL context cannot stick to the next cycle.
"""
import base64
import gzip
import http.client
import socket
import ssl
import time
import zlib
from collections import defaultdict
from datetime import timedelta
from urllib.parse import urljoin, urlsplit

from apps.commondata.collector.budget import outbound
from apps.commondata.collector.errors import BudgetExhausted, PollError
from apps.commondata.collector.stage import Outcome, Record, record_batch
from apps.commondata.collector.website_sites import probe_targets, seed_targets

# The seed, so a cycle with no stored list still probes the original six. Tests patch this.
SITES = seed_targets()

LEVELS = ("dns", "tls", "http", "app")
VERDICT = "verdict"
DATASETS = (*LEVELS, VERDICT)
RETRY_DELAY_SECONDS = 2
RETENTION_DAYS = 30
SLOW_MS = 3000
CERT_WARN_DAYS = 14
# The handshake budget is the standalone TLS socket timeout. The old requests
# connect budget of 5s covered the handshake and is what expired at ~5,006 ms.
CONNECT_TIMEOUT = 8
READ_TIMEOUT = 10
MAX_REDIRECTS = 4
USER_AGENT = "agora-collector/1 (+https://junglestem.com)"
_REDIRECTS = (301, 302, 303, 307, 308)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    pause = sleep or time.sleep
    probe = prober or RealProber()
    prune_before = now - timedelta(days=RETENTION_DAYS)
    # Read this cycle's list. A stored list replaces the seed, and an empty list probes nothing.
    sites = probe_targets(settings) if isinstance(settings, dict) and "sites" in settings else SITES
    attempts = []
    try:
        for slug, host, url in sites:
            attempts.append((slug, _read_site(probe, host, url)))
        initial_attempts = dict(attempts)
        if any(_retry(item) for _slug, item in attempts):
            pause(RETRY_DELAY_SECONDS)
            for index, ((slug, initial), (_, host, url)) in enumerate(zip(attempts, sites)):
                if not _retry(initial):
                    continue
                retry = _read_site(probe, host, url)
                if retry["error"] is not None:
                    initial["levels"] = {
                        level: {**payload, "retry_error": retry["error"]}
                        for level, payload in initial["levels"].items()
                    }
                    initial["verdict"] = {**initial["verdict"], "retry_error": retry["error"]}
                    continue
                retry["levels"] = {
                    level: {**retry["levels"][level], "initial_attempt": initial["levels"][level]}
                    for level in LEVELS
                }
                retry["verdict"] = {**retry["verdict"], "initial_attempt": initial["verdict"]}
                attempts[index] = slug, retry
    except BudgetExhausted:
        return _from_attempts(attempts, prune_before, budget_limited=True)
    _classify_egress(attempts, initial_attempts)
    return _from_attempts(attempts, prune_before)


def _addresses(item):
    return {
        entry["socket_address"][0]
        for entry in item["levels"]["dns"].get("addresses", ())
    }


def _classify_egress(attempts, initial_attempts):
    """Flag a shared-address pattern using only evidence from this complete cycle."""
    groups = defaultdict(list)
    healthy = []
    for slug, item in attempts:
        initial = initial_attempts[slug]
        if item["error"] is not None or item["verdict"].get("retry_error"):
            # The complete membership of the address groups is unknown.
            return
        addresses = _addresses(item)
        initial_addresses = _addresses(initial)
        if not addresses or not initial_addresses:
            if any(attempt["levels"]["dns"]["state"] != "down" for attempt in (initial, item)):
                return
            continue
        for address in addresses | initial_addresses:
            groups[address].append((item, initial, addresses, initial_addresses))
        if item["levels"]["http"]["state"] == initial["levels"]["http"]["state"] == "up":
            healthy.append(addresses | initial_addresses)

    for address, group in groups.items():
        if len(group) < 2 or not any(address not in addresses for addresses in healthy):
            continue
        if all(
            addresses == initial_addresses == {address}
            and item is not initial
            and item["connect_timeout"] and initial["connect_timeout"]
            for item, initial, addresses, initial_addresses in group
        ):
            for item, _, _, _ in group:
                item["verdict"].update(
                    state="egress_blocked",
                    detail=f"Suspected collector egress filtering at {address}: "
                           f"all {len(group)} watched sites on the address timed out connecting "
                           "on both attempts while other addresses answered normally.",
                )


def _from_attempts(attempts, prune_before, *, budget_limited=False):
    records = record_batch()
    failed = False
    error_class = None
    for slug, item in attempts:
        if item["error"] is not None:
            failed, error_class = True, item["error"]
            for level in DATASETS:
                records.append(Record(level, slug, state="failed", error_class=error_class, prune_before=prune_before))
            continue
        if retry_error := item["verdict"].get("retry_error"):
            failed, error_class = True, retry_error
        for level in LEVELS:
            records.append(Record(level, slug, item["levels"][level], prune_before=prune_before, snapshot=True))
        records.append(Record(VERDICT, slug, item["verdict"], prune_before=prune_before, snapshot=True))
    # The stored list is the whole set for this cycle, including when it names
    # nothing. Retention has to cover a site that was not probed, or removing
    # the last site leaves its current facts with no endpoint to age them.
    # A budget stop keeps the sites already read and does not age out the rest.
    if budget_limited:
        return Outcome(records, failed=failed, error_class=error_class,
                       budget_limited=not failed, prune_before=prune_before)
    return Outcome(
        records, failed=failed, error_class=error_class,
        prune_before=prune_before, prune_datasets=DATASETS,
    )


def _read_site(probe, host, url):
    try:
        levels, connect_timeout = _probe(probe, host, url)
    except (BudgetExhausted, PollError):
        raise
    except Exception as exc:
        return {"error": type(exc).__name__, "levels": None, "verdict": None}
    return {"error": None, "levels": levels, "verdict": _verdict(levels), "connect_timeout": connect_timeout}


def _retry(item):
    if item["error"] is not None:
        return False
    return item["verdict"]["state"] == "unknown" or any(
        level["state"] == "down" for level in item["levels"].values()
    )


def _probe(probe, host, url):
    dns = _level(probe.dns(host))
    if dns["state"] == "down":
        unknown = {"state": "unknown", "detail": "not reached (dns down)", "latency_ms": None}
        return {"dns": dns, "tls": unknown, "http": unknown, "app": unknown}, False
    # Injected probers still answer tls and http separately. The live prober uses one socket.
    observe = getattr(probe, "observe", None)
    if observe is not None:
        tls, http, app = observe(host, url)
        return ({"dns": dns, "tls": _level(tls), "http": _level(http), "app": _level(app)},
                getattr(tls, "connect_timeout", False))
    http, app = probe.http(url)
    return {"dns": dns, "tls": _level(probe.tls(host)), "http": _level(http), "app": _level(app)}, False


def _level(result):
    if isinstance(result, dict):
        return result
    payload = {"state": result.state, "latency_ms": result.latency_ms, "detail": result.detail}
    payload.update(getattr(result, "data", {}) or {})
    return payload


def _verdict(levels):
    states = {level: levels[level]["state"] for level in LEVELS}
    failing = next((level for level in LEVELS if states.get(level) == "down"), None)
    degraded = next((level for level in LEVELS if states.get(level) == "responding"), None)
    if any(states[level] == "down" for level in ("dns", "tls", "http")):
        state = "down"
    # An answer to the HTTPS request confirms TLS even if the standalone probe timed out.
    elif states["http"] == "unknown":
        state = "unknown"
    elif failing or degraded:
        state = "responding"
    else:
        state = "up"
    disagreement = None
    for index, lower in enumerate(LEVELS):
        if states.get(lower) != "down":
            continue
        above = [higher for higher in LEVELS[index + 1:] if states.get(higher) == "up"]
        if above:
            disagreement = {"down": lower, "up_above": above}
            break
    return {
        "state": state, "failing_level": failing or degraded, "disagreement": disagreement,
        "latency_ms": levels.get("http", {}).get("latency_ms"), "levels": states,
    }


class RealProber:
    """The live probe. Tests pass their own prober and never construct this."""

    def dns(self, host):
        start = time.monotonic()
        try:
            addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            return _result("down", _ms(start), f"does not resolve ({exc.__class__.__name__})")
        count = len({info[4][0] for info in addresses})
        return _result("up", _ms(start), f"resolves to {count} address(es)", {
            "addresses": [
                {"family": int(family), "socket_type": int(kind), "protocol": protocol,
                 "canonical_name": name, "socket_address": list(address)}
                for family, kind, protocol, name, address in addresses
            ],
        })

    def observe(self, host, url):
        """One connection for the certificate and the page. A new socket every call.

        The shared host lane stays held through the handshake, the HTTP request,
        the response, and the close. A redirect claims the next host on its own hop.
        """
        started = time.monotonic()
        current_host, current_url = host, url
        cert = None
        tls_ms = None
        peer_certificates = []
        responses = []
        for hop in range(MAX_REDIRECTS + 1):
            connect_started = None
            try:
                with outbound(f"https://{current_host}/"):
                    connect_started = time.monotonic()
                    conn = _open(current_host)
                    connect_started = None
                    try:
                        peer = conn.sock.getpeercert()
                        peer_certificates.append({
                            "url": current_url, "certificate": peer,
                            "der_base64": _base64(conn.sock.getpeercert(binary_form=True)),
                        })
                        if cert is None:
                            tls_ms = _ms(started)
                            if not peer or "notAfter" not in peer:
                                raise ssl.SSLError("peer certificate missing")
                            cert = peer
                        conn.sock.settimeout(READ_TIMEOUT)
                        status, location, encoding, body = _read(conn, current_url, responses)
                    finally:
                        conn.close()
            except TimeoutError as exc:
                if cert is None:
                    return _timed_out(started, exc, connect_started)
                return _cert_result(cert, tls_ms, peer_certificates), _http_timeout(started, exc, responses), _not_reached()
            except (OSError, http.client.HTTPException) as exc:
                if cert is None:
                    return _handshake_failed(started, exc)
                return _cert_result(cert, tls_ms, peer_certificates), _http_down(started, exc, responses), _not_reached()
            if status in _REDIRECTS and location and hop < MAX_REDIRECTS:
                nxt = urljoin(current_url, location)
                parts = urlsplit(nxt)
                if parts.scheme == "https" and parts.hostname:
                    current_host, current_url = parts.hostname, nxt
                    continue
            return (
                _cert_result(cert, tls_ms, peer_certificates),
                _http_result(status, _ms(started), responses),
                _app_result(_decode(body, encoding)),
            )


def _open(host):
    """A new stdlib connection. Closed by the caller, including when the handshake fails.

    The caller holds the shared host lane across connect, the request, and the close.
    A redirect to another host claims that host on the next hop.
    """
    context = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, 443, timeout=CONNECT_TIMEOUT, context=context)
    try:
        conn.connect()
    except Exception:
        conn.close()
        raise
    return conn


def _read(conn, url, responses):
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    conn.request("GET", path, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,*/*",
        "Accept-Encoding": "identity",
        "Connection": "close",
    })
    response = conn.getresponse()
    observation = {
        "url": url, "status_code": response.status,
        "headers": [{"name": name, "value": value} for name, value in response.getheaders()],
    }
    responses.append(observation)
    try:
        body = response.read()
    except http.client.IncompleteRead as exc:
        observation["body_base64"] = _base64(exc.partial)
        raise
    observation["body_base64"] = _base64(body)
    return response.status, response.getheader("Location"), response.getheader("Content-Encoding"), body


def _base64(payload):
    return base64.b64encode(payload).decode("ascii")


def _decode(payload, encoding):
    if not encoding or not payload:
        return payload or b""
    kind = encoding.split(",")[-1].strip().lower()
    try:
        if kind == "gzip":
            return gzip.decompress(payload)
        if kind == "deflate":
            try:
                return zlib.decompress(payload)
            except zlib.error:
                return zlib.decompress(payload, -zlib.MAX_WBITS)
    except (OSError, zlib.error, EOFError):
        return payload
    return payload


def _cert_result(cert, latency_ms, peer_certificates):
    days_left = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
    state = "up" if days_left >= CERT_WARN_DAYS else "responding"
    return _result(state, latency_ms, f"certificate valid for {days_left} more days", {"cert_days_left": days_left, "peer_certificates": peer_certificates})


def _timed_out(started, exc, connect_started):
    latency_ms = _ms(started)
    detail = f"TLS probe timed out ({exc.__class__.__name__})"
    tls = _result("unknown", latency_ms, detail)
    tls.connect_timeout = connect_started is not None and _ms(connect_started) >= CONNECT_TIMEOUT * 1000
    return tls, _http_timeout(started, exc), _not_reached()


def _http_timeout(started, exc, responses=()):
    return _result("unknown", _ms(started), f"HTTP probe timed out ({exc.__class__.__name__})", {"responses": responses} if responses else None)


def _handshake_failed(started, exc):
    return (
        _result("down", _ms(started), f"handshake failed ({exc.__class__.__name__})"),
        _result("unknown", None, "not reached"),
        _not_reached(),
    )


def _http_down(started, exc, responses):
    return _result("down", _ms(started), f"no response ({exc.__class__.__name__})", {"responses": responses} if responses else None)


def _http_result(status, latency, responses):
    data = {"status_code": status, "responses": responses}
    if status >= 400:
        return _result("responding", latency, f"answered with status {status}", data)
    if latency > SLOW_MS:
        return _result("responding", latency, f"slow answer, status {status}", data)
    return _result("up", latency, f"status {status}", data)


def _app_result(body):
    text = body[:4096].decode("utf-8", "replace").lower()
    if "<html" in text or "<!doctype html" in text:
        return _result("up", None, "HTML page returned", {"content_length": len(body)})
    return _result("responding", None, "response is not an HTML page")


def _not_reached():
    return _result("unknown", None, "not reached")


class _result:
    def __init__(self, state, latency_ms, detail, data=None):
        self.state, self.latency_ms, self.detail, self.data = state, latency_ms, detail, data or {}


def _ms(start):
    return int((time.monotonic() - start) * 1000)
