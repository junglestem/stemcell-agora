"""Read-only GoDaddy poll. Domains are paged; each zone is read whole with GET /records.

The Moab adapter asked only for A, CNAME, and MX. This poll asks for the whole zone so every
record type the API returns is staged. Requests are paced by the injected sleep.

One sweep is serial. ``GET /v1/domains`` uses GoDaddy's marker cursor (``limit`` plus the last
domain), one page at a time. Each domain then costs one ``GET /v1/domains/{domain}/records``.
Nothing is fetched in parallel. For N domains that fit in P pages the sweep is P + N requests.
P is 1 while N is at most 1000, so a full sweep is 1 + N until the account passes that.

GoDaddy's window is 600 requests per about 23 minutes, shared by every endpoint and every
consumer of the credential. A cycle stops at that 600, or sooner when ``RateLimit-Remaining``
hits 0, and the same unfetched domains continue on the next cycle. The cadence is 300 seconds,
so repeating a full sweep every cycle stays inside the window only while 1 + N stays under
about 130. Stopping early is the pacing lever. Domains and record types are not dropped.

Every response, including a 429, logs ``RateLimit-Limit``, ``RateLimit-Remaining``, and
``RateLimit-Reset``. A 429 whose headers name a wait comes back at that wait. A 429 that
names none waits out the published window instead of the 300 second cadence.
"""
import logging
import re
from urllib.parse import quote

from apps.commondata.collector.errors import BudgetExhausted, PollError
from apps.commondata.collector.http import rate_limit_snapshot, status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials

logger = logging.getLogger(__name__)

HOST = "https://api.godaddy.com"
PAGE_SIZE = 1000
PACE_SECONDS = 1.1
# The published window when a 429 does not state a wait. Their example reset is 1399 seconds.
WINDOW_SECONDS = 23 * 60
WINDOW_REQUESTS = 600
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
DOMAIN_DATASET = "domain"
DNS_RECORD_DATASET = "dns_record"

DATASETS = (DOMAIN_DATASET, DNS_RECORD_DATASET)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "GODADDY_API_KEY", "GODADDY_API_SECRET")
    headers = {
        "Authorization": f"sso-key {credentials['GODADDY_API_KEY']}:{credentials['GODADDY_API_SECRET']}",
        "Accept": "application/json",
    }
    pause = sleep or _pause
    plan = _plan(state_cursor)
    records = []
    snapshot = None
    calls = 0
    seen = set(plan["pending"])

    while not plan["list_done"]:
        if _blocked(calls, snapshot):
            return _partial(records, plan, snapshot)
        try:
            page, snapshot = _list_page(http, headers, plan["list_marker"])
        except BudgetExhausted:
            return _budget(records, plan)
        except PollError as exc:
            if exc.error_class == "HTTP_429" and records:
                return _partial(records, plan, exc.rate_limit, exc.retry_after)
            raise
        calls += 1
        if len(page) > PAGE_SIZE:
            raise PollError("invalid_response")
        for item in page:
            if not isinstance(item, dict) or not isinstance(item.get("domain"), str):
                raise PollError("invalid_response")
            name = item["domain"].lower()
            if name in seen or not NAME.fullmatch(name):
                raise PollError("invalid_response")
            seen.add(name)
            plan["pending"].append(name)
            records.append(Record(DOMAIN_DATASET, name, item, snapshot=True))
        if len(page) < PAGE_SIZE:
            plan["list_done"] = True
            plan["list_marker"] = None
        else:
            plan["list_marker"] = page[-1]["domain"].lower()

    while plan["pending"]:
        if _blocked(calls, snapshot):
            return _partial(records, plan, snapshot)
        pause(PACE_SECONDS)
        name = plan["pending"].pop(0)
        if not NAME.fullmatch(name):
            raise PollError("invalid_response")
        try:
            payload, snapshot = _get(http, headers, f"/v1/domains/{quote(name, safe='')}/records", missing_ok=True)
        except BudgetExhausted:
            plan["pending"].insert(0, name)
            return _budget(records, plan)
        except PollError as exc:
            if exc.error_class == "HTTP_429" and records:
                plan["pending"].insert(0, name)
                return _partial(records, plan, exc.rate_limit, exc.retry_after)
            raise
        calls += 1
        for item_index, item in enumerate(payload):
            if not isinstance(item, dict):
                raise PollError("invalid_response")
            records.append(Record(
                DNS_RECORD_DATASET, f"{name}:{item.get('type')}:{item.get('name')}:{item_index}", item, snapshot=True,
            ))
    wait = _resume_wait(snapshot) if _blocked(calls, snapshot) else None
    return Outcome(records, cursor={}, resume_after=wait, rate_limit=_reported(snapshot))


def _plan(state_cursor):
    fresh = {"list_done": False, "list_marker": None, "pending": []}
    if not isinstance(state_cursor, dict) or not state_cursor:
        return fresh
    pending = state_cursor.get("pending") or []
    marker = state_cursor.get("list_marker")
    if not isinstance(pending, list) or any(not isinstance(item, str) for item in pending):
        return fresh
    if marker is not None and not isinstance(marker, str):
        return fresh
    return {
        "list_done": bool(state_cursor.get("list_done")),
        "list_marker": marker,
        "pending": [item.lower() for item in pending],
    }


def _blocked(calls, snapshot):
    """True when another request would pass the window, or the server says none remain."""
    if calls >= WINDOW_REQUESTS:
        return True
    return bool(snapshot) and snapshot.get("remaining") == 0


def _budget(records, plan):
    """Stage the sweep read so far. The next cycle continues the same cursor."""
    return Outcome(records, cursor=_cursor(plan), budget_limited=True)


def _partial(records, plan, snapshot, wait=None):
    """Stage what this cycle read and continue the same domains after the window opens."""
    if wait is None or wait <= 0:
        wait = _resume_wait(snapshot)
    return Outcome(
        records, cursor=_cursor(plan), resume_after=wait, rate_limit=_reported(snapshot),
    )


def _cursor(plan):
    return {
        "list_done": bool(plan["list_done"]),
        "list_marker": plan["list_marker"],
        "pending": list(plan["pending"]),
    }


def _resume_wait(snapshot):
    reset = None if not snapshot else snapshot.get("reset_seconds")
    if reset is not None and reset > 0:
        return reset
    return WINDOW_SECONDS


def _reported(snapshot):
    """A snapshot health can store. Missing headers stay visible as empty counts."""
    if not snapshot:
        return {"limit": None, "remaining": None, "reset_seconds": None}
    return snapshot


def _list_page(http, headers, marker):
    params = {"limit": PAGE_SIZE}
    if marker:
        params["marker"] = marker
    return _get(http, headers, "/v1/domains", params=params)


def _get(http, headers, path, *, params=None, missing_ok=False):
    try:
        response = http.request("GET", HOST + path, headers=headers, params=params)
    except PollError as exc:
        status = exc.error_class.removeprefix("HTTP_") if exc.error_class.startswith("HTTP_") else exc.error_class
        _log_rate_limit(status, exc.rate_limit, path)
        if exc.error_class == "HTTP_429":
            raise _closed_window(exc) from None
        raise
    snapshot = rate_limit_snapshot(response.headers)
    _log_rate_limit(response.status_code, snapshot, path)
    if missing_ok and response.status_code == 404:
        return [], snapshot
    if response.status_code != 200:
        raise status_error(response)
    payload = response.json()
    if not isinstance(payload, list):
        raise PollError("invalid_response")
    return payload, snapshot


def _closed_window(exc):
    """A 429 waits at least the stated reset, or the published window when it stated none."""
    wait = exc.retry_after or 0
    if wait <= 0:
        wait = WINDOW_SECONDS
    return PollError("HTTP_429", retry_after=wait, rate_limit=_reported(exc.rate_limit))


def _log_rate_limit(status, snapshot, path):
    snapshot = snapshot or {}
    logger.info(
        "godaddy rate limit status=%s limit=%s remaining=%s reset=%s path=%s",
        status, snapshot.get("limit"), snapshot.get("remaining"), snapshot.get("reset_seconds"), path,
    )


def _pause(seconds):
    import time
    time.sleep(seconds)
