"""Read-only Square poll. GET lists and POST searches. The demo twin is not polled.

List payments and list payouts treat an omitted ``begin_time`` as now minus one year.
One request from 1970 is not a range those endpoints answer, and a v1-style floor
rejects a timestamp on the epoch. This poll reads every location, then asks each
location for payments and payouts in windows of ``WINDOW_DAYS``, newest first, back
to the day after the epoch. An older window that Square rejects as a time floor
stops that walk. A refusal of the newest window is a failed dataset.

Search orders with no state filter does not return completed sales. This poll asks
for every order state. Customers are the unfiltered SearchCustomers read, and a
reported count has to match the pages. Subscriptions and bank accounts stay
unfiltered merchant lists.

A refused dataset is one failed record carrying the Square error code. The other
datasets still stage. Hitting the page cap raises ``PollError("too_many")``. A
location-scoped object with no location is a failed record for that object.
Staging keeps every returned row; the integration's org node, domain, and public
flag decide who can read it.

A read that finishes HTTP 200, with no errors and no rows, stages one settled
``_empty.<dataset>`` fact. That is the same empty-evidence shape UniFi uses, so
health can tell an answered-empty dataset from one that never staged and from
one that failed. Rows and refusals stage as they do today.
"""

import re
from datetime import datetime, timedelta, timezone

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record, empty_dataset

from .common import require_credentials, require_setting, source_id

HOSTS = {"production": "https://connect.squareup.com", "sandbox": "https://connect.squareupsandbox.com"}
API_VERSION = "2026-11-18"
PAGE_SIZE = 100
SEARCH_PAGE_SIZE = 500
LOCATIONS_PER_SEARCH = 10
MAX_PAGES = 500
# Square's list endpoints default to one year. A longer single request is not that default.
WINDOW_DAYS = 364
# The epoch instant itself is rejected ("cannot be before 1970-01-01T00:00:00.000Z").
HISTORY_FLOOR = datetime(1970, 1, 2, tzinfo=timezone.utc)
# An older window may answer with these and still have nothing left to read.
TIME_FLOOR = frozenset({"HTTP_400", "INVALID_TIME", "INVALID_TIME_RANGE", "INVALID_VALUE"})
ORDER_STATES = ("OPEN", "COMPLETED", "CANCELED", "DRAFT")
LOCATIONS_DATASET = "locations"
CUSTOMERS_DATASET = "customers"
PAYMENTS_DATASET = "payments"
ORDERS_DATASET = "orders"
SUBSCRIPTIONS_DATASET = "subscriptions"
BANK_ACCOUNTS_DATASET = "bank_accounts"
PAYOUTS_DATASET = "payouts"

DATASETS = (
    LOCATIONS_DATASET,
    CUSTOMERS_DATASET,
    PAYMENTS_DATASET,
    ORDERS_DATASET,
    SUBSCRIPTIONS_DATASET,
    BANK_ACCOUNTS_DATASET,
    PAYOUTS_DATASET,
)

# Health reads these beside the dataset. A settled fact here is an answered-empty read.
EMPTY_MARKERS = {name: empty_dataset(name) for name in DATASETS}

# These datasets are one location's rows. Customers and bank accounts are the merchant's.
LOCATION_DATASETS = {PAYMENTS_DATASET, ORDERS_DATASET, SUBSCRIPTIONS_DATASET, PAYOUTS_DATASET}
_ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "SQUARE_ACCESS_TOKEN")
    environment = str(require_setting(settings, "SQUARE_ENVIRONMENT")).lower()
    host = HOSTS.get(environment)
    if host is None:
        raise PollError("refused_environment")
    headers = {
        "Authorization": f"Bearer {credentials['SQUARE_ACCESS_TOKEN']}",
        "Square-Version": API_VERSION,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    locations = _locations(http, host, headers)
    # Empty evidence is settled and has no site. It is not a location id.
    location_ids = [
        record.scope["site"] for record in locations
        if record.state == "settled" and not record.empty
    ]
    records = list(locations)
    records += _covered(CUSTOMERS_DATASET, _one(
        http, host, headers, "POST", "/v2/customers/search", CUSTOMERS_DATASET, body={
            "limit": PAGE_SIZE, "count": True,
        },
    ))
    records += _history(http, host, headers, "/v2/payments", PAYMENTS_DATASET, location_ids, now)
    records += _orders(http, host, headers, location_ids)
    records += _covered(SUBSCRIPTIONS_DATASET, _one(
        http, host, headers, "POST", "/v2/subscriptions/search", SUBSCRIPTIONS_DATASET, body={},
    ))
    records += _covered(BANK_ACCOUNTS_DATASET, _one(
        http, host, headers, "GET", "/v2/bank-accounts", BANK_ACCOUNTS_DATASET,
    ))
    records += _history(http, host, headers, "/v2/payouts", PAYOUTS_DATASET, location_ids, now)
    return Outcome(records)


def _locations(http, host, headers):
    """Every location the credential can see, kept as its own record. A bad row fails the poll."""
    page = _read(http, "GET", host + "/v2/locations", headers)
    if not isinstance(page, dict):
        raise PollError("invalid_response")
    rows = _rows(page, "locations")
    records = []
    seen = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise PollError("invalid_response")
        identity = row.get("id")
        if not isinstance(identity, str) or not identity or identity in seen:
            raise PollError("invalid_response")
        seen.add(identity)
        records.append(Record(
            LOCATIONS_DATASET, source_id(row, index, "id"), row, scope={"site": identity}, snapshot=True,
        ))
    return _covered(LOCATIONS_DATASET, records)


def _history(http, host, headers, path, dataset, locations, now):
    """One complete read per location, newest window first. No locations uses the default location."""
    records = []
    seen = set()
    answered = False
    for location in locations or [None]:
        for index, (begin, end) in enumerate(_windows(now)):
            params = {"begin_time": begin, "end_time": end, "sort_order": "ASC", "limit": PAGE_SIZE}
            if location is not None:
                params["location_id"] = location
            try:
                records.extend(_pages(
                    http, host, headers, "GET", path, dataset, params=params, seen=seen,
                ))
                answered = True
            except PollError as exc:
                propagate_throttle(exc)
                if exc.error_class == "too_many":
                    raise
                if index and exc.error_class in TIME_FLOOR:
                    break
                records.append(Record(dataset, "poll", state="failed", error_class=exc.error_class))
                return records
    if not answered:
        return records
    return _covered(dataset, records)


def _orders(http, host, headers, locations):
    """Search every account location, every order state. The endpoint rejects an empty location list."""
    if not locations:
        return []
    records = []
    query = {
        "filter": {"state_filter": {"states": list(ORDER_STATES)}},
        "sort": {"sort_field": "CREATED_AT", "sort_order": "DESC"},
    }
    for start in range(0, len(locations), LOCATIONS_PER_SEARCH):
        records += _one(http, host, headers, "POST", "/v2/orders/search", ORDERS_DATASET, body={
            "location_ids": locations[start:start + LOCATIONS_PER_SEARCH],
            "limit": SEARCH_PAGE_SIZE,
            "query": query,
        })
    return _covered(ORDERS_DATASET, records)


def _covered(dataset, records):
    """Rows and a refusal stage as themselves. A finished read with neither is answered-empty."""
    if records:
        return records
    return [Record(dataset, "poll", {"data": []}, empty=True)]


def _one(http, host, headers, method, path, dataset, *, params=None, body=None):
    """One dataset. A refusal is that dataset's failed record. The page cap still fails the poll."""
    try:
        return _pages(http, host, headers, method, path, dataset, params=params, body=body)
    except PollError as exc:
        propagate_throttle(exc)
        if exc.error_class == "too_many":
            raise
        return [Record(dataset, "poll", state="failed", error_class=exc.error_class)]


def _pages(http, host, headers, method, path, key, *, params=None, body=None, seen=None):
    seen = set() if seen is None else seen
    cursor = None
    records = []
    total = None
    for _ in range(MAX_PAGES):
        if method == "GET":
            query = dict(params or {})
            if cursor:
                query["cursor"] = cursor
            page = _read(http, "GET", host + path, headers, params=query)
        else:
            payload = dict(body or {})
            if cursor:
                payload["cursor"] = cursor
            page = _read(http, "POST", host + path, headers, json=payload)
        if not isinstance(page, dict):
            raise PollError("invalid_response")
        if "count" in page:
            count = page.get("count")
            if type(count) is not int or count < 0:
                raise PollError("invalid_response")
            if total is None:
                total = count
            elif total != count:
                raise PollError("invalid_response")
        rows = _rows(page, key)
        page_ids = set()
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or not row.get("id"):
                raise PollError("invalid_response")
            identity = row["id"]
            if identity in page_ids:
                raise PollError("invalid_response")
            page_ids.add(identity)
            if identity in seen:
                continue
            seen.add(identity)
            scope, scope_error = _location_scope(key, row)
            if scope_error:
                records.append(Record(key, identity, state="failed", error_class=scope_error))
                continue
            records.append(Record(key, source_id(row, index, "id"), row, scope=scope, snapshot=True))
        following = page.get("cursor")
        if not following:
            if total is not None and total != sum(1 for record in records if record.state == "settled"):
                raise PollError("invalid_response")
            return records
        if following == cursor or not isinstance(following, str):
            raise PollError("invalid_response")
        cursor = following
    raise PollError("too_many")


def _rows(page, key):
    """The dataset list. Square's empty result is a missing key or an empty object, not a refusal."""
    raw = page.get(key)
    if raw is None or raw == {}:
        return []
    if not isinstance(raw, list):
        raise PollError("invalid_response")
    return raw


def _windows(now):
    """Newest ``WINDOW_DAYS`` first. The walk stops the day after the epoch."""
    moment = now.astimezone(timezone.utc)
    windows = []
    while moment > HISTORY_FLOOR:
        begin = max(HISTORY_FLOOR, moment - timedelta(days=WINDOW_DAYS))
        windows.append((
            begin.strftime("%Y-%m-%dT%H:%M:%SZ"),
            moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ))
        if begin == HISTORY_FLOOR:
            break
        moment = begin
    return windows


def _location_scope(key, row):
    """The location this object belongs to. A location-scoped object must name one."""
    location = row.get("location_id") if isinstance(row, dict) else None
    if key not in LOCATION_DATASETS and location in (None, ""):
        return None, None
    if not isinstance(location, str) or not location:
        return None, "missing_scope"
    return {"site": location}, None


def _read(http, method, url, headers, **kwargs):
    response = http.request(method, url, headers=headers, **kwargs)
    if response.status_code != 200:
        code = None
        try:
            code = _error_code(response.json())
        except PollError:
            code = None
        raise status_error(response, error_class=code or f"HTTP_{response.status_code}")
    page = response.json()
    if isinstance(page, dict) and page.get("errors"):
        raise PollError(_error_code(page) or "invalid_response")
    return page


def _error_code(page):
    """Square's machine code, when the body is an error list. Detail text stays out."""
    errors = page.get("errors") if isinstance(page, dict) else None
    if not isinstance(errors, list) or not errors or not isinstance(errors[0], dict):
        return None
    code = errors[0].get("code")
    if isinstance(code, str) and _ERROR_CODE.fullmatch(code):
        return code
    return None
