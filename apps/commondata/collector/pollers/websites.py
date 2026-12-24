"""Probe the six public sites. A down or inconclusive verdict is retried once; only the final observation is staged.

Pending and transient fact states are not used: ``facts_fact`` allows settled or failed. Latency stays
on the http fact. The probe does not write the telemetry hypertable.
"""
import socket
import ssl
import time
from datetime import timedelta

from apps.commondata.collector.stage import Outcome, Record

from .hosts import WEBSITE_SITES as SITES

LEVELS = ("dns", "tls", "http", "app")
VERDICT = "verdict"
DATASETS = (*LEVELS, VERDICT)
RETRY_DELAY_SECONDS = 2
RETENTION_DAYS = 30
SLOW_MS = 3000
CERT_WARN_DAYS = 14
USER_AGENT = "agora-collector/1 (+https://junglestem.com)"


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    pause = sleep or time.sleep
    probe = prober or RealProber()
    records = []
    failed = False
    error_class = None
    prune_before = now - timedelta(days=RETENTION_DAYS)
    for slug, host, url in SITES:
        try:
            levels = _probe(probe, host, url)
            verdict = _verdict(levels)
            if verdict["state"] == "unknown" or any(
                item["state"] == "down" for item in levels.values()
            ):
                pause(RETRY_DELAY_SECONDS)
                levels = _probe(probe, host, url)
                verdict = _verdict(levels)
        except Exception as exc:
            failed, error_class = True, type(exc).__name__
            for level in DATASETS:
                records.append(Record(level, slug, state="failed", error_class=error_class, prune_before=prune_before))
            continue
        for level in LEVELS:
            records.append(Record(level, slug, levels[level], prune_before=prune_before))
        records.append(Record(VERDICT, slug, verdict, prune_before=prune_before))
    return Outcome(records, failed=failed, error_class=error_class)


def _probe(probe, host, url):
    dns = _level(probe.dns(host))
    if dns["state"] == "down":
        unknown = {"state": "unknown", "detail": "not reached (dns down)", "latency_ms": None}
        return {"dns": dns, "tls": unknown, "http": unknown, "app": unknown}
    http, app = probe.http(url)
    return {"dns": dns, "tls": _level(probe.tls(host)), "http": _level(http), "app": _level(app)}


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
            addresses = {info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        except socket.gaierror as exc:
            return _result("down", _ms(start), f"does not resolve ({exc.__class__.__name__})")
        return _result("up", _ms(start), f"resolves to {len(addresses)} address(es)")

    def tls(self, host):
        start = time.monotonic()
        try:
            context = ssl.create_default_context()
            with socket.create_connection((host, 443), timeout=8) as raw, context.wrap_socket(raw, server_hostname=host) as tls:
                cert = tls.getpeercert()
        except TimeoutError as exc:
            return _result("unknown", _ms(start), f"TLS probe timed out ({exc.__class__.__name__})")
        except OSError as exc:
            return _result("down", _ms(start), f"handshake failed ({exc.__class__.__name__})")
        days_left = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
        state = "up" if days_left >= CERT_WARN_DAYS else "responding"
        return _result(state, _ms(start), f"certificate valid for {days_left} more days", {"cert_days_left": days_left})

    def http(self, url):
        import requests

        start = time.monotonic()
        try:
            response = requests.get(url, timeout=(5, 10), headers={"User-Agent": USER_AGENT}, allow_redirects=True)
        except requests.Timeout as exc:
            return _result("unknown", _ms(start), f"HTTP probe timed out ({exc.__class__.__name__})"), _result(
                "unknown", None, "not reached",
            )
        except requests.RequestException as exc:
            down = _result("down", _ms(start), f"no response ({exc.__class__.__name__})")
            return down, _result("unknown", None, "not reached")
        latency = int(response.elapsed.total_seconds() * 1000)
        status = response.status_code
        if status >= 400:
            http = _result("responding", latency, f"answered with status {status}", {"status_code": status})
            app = _result("responding", None, "error page")
        else:
            if latency > SLOW_MS:
                http = _result("responding", latency, f"slow answer, status {status}", {"status_code": status})
            else:
                http = _result("up", latency, f"status {status}", {"status_code": status})
            body = response.text[:4096].lower()
            if "<html" in body or "<!doctype html" in body:
                app = _result("up", None, "HTML page returned", {"content_length": len(response.content)})
            else:
                app = _result("responding", None, "response is not an HTML page")
        return http, app


class _result:
    def __init__(self, state, latency_ms, detail, data=None):
        self.state, self.latency_ms, self.detail, self.data = state, latency_ms, detail, data or {}


def _ms(start):
    return int((time.monotonic() - start) * 1000)
