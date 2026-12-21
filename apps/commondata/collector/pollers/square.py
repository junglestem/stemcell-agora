"""Read-only Square poll. GET lists and two POST searches. The demo twin is not polled.

Payments, orders, and payouts keep the adapter's 30-day request window. Each returned object is staged whole.
A payment, order, subscription, or payout declares its ``location_id`` as the site. An object that
names no location stays untagged. A location-scoped object with no location is rejected.
"""
from datetime import timedelta

from apps.commondata.collector.errors import PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials, require_setting, source_id

HOSTS = {"production": "https://connect.squareup.com", "sandbox": "https://connect.squareupsandbox.com"}
API_VERSION = "2026-11-18"
PAGE_SIZE = 100
SEARCH_PAGE_SIZE = 500
LOCATIONS_PER_SEARCH = 10
MAX_PAGES = 500
WINDOW_DAYS = 30
CUSTOMERS_DATASET = "customers"
PAYMENTS_DATASET = "payments"
ORDERS_DATASET = "orders"
SUBSCRIPTIONS_DATASET = "subscriptions"
BANK_ACCOUNTS_DATASET = "bank_accounts"
PAYOUTS_DATASET = "payouts"

DATASETS = (
    CUSTOMERS_DATASET,
    PAYMENTS_DATASET,
    ORDERS_DATASET,
    SUBSCRIPTIONS_DATASET,
    BANK_ACCOUNTS_DATASET,
    PAYOUTS_DATASET,
)

# These datasets are one location's rows. Customers and bank accounts are the merchant's.
LOCATION_DATASETS = {PAYMENTS_DATASET, ORDERS_DATASET, SUBSCRIPTIONS_DATASET, PAYOUTS_DATASET}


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
    stamp = lambda moment: moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    since = now - timedelta(days=WINDOW_DAYS)
    records = []
    records += _pages(http, host, headers, "GET", "/v2/customers", CUSTOMERS_DATASET, params={"limit": PAGE_SIZE})
    payments = _pages(http, host, headers, "GET", "/v2/payments", PAYMENTS_DATASET, params={
        "begin_time": stamp(since), "end_time": stamp(now), "sort_order": "ASC", "limit": PAGE_SIZE,
    })
    records += payments
    locations = sorted({row.payload.get("location_id") for row in payments if isinstance(row.payload, dict) and row.payload.get("location_id")})
    for start in range(0, len(locations), LOCATIONS_PER_SEARCH):
        records += _pages(http, host, headers, "POST", "/v2/orders/search", ORDERS_DATASET, body={
            "location_ids": locations[start:start + LOCATIONS_PER_SEARCH],
            "limit": SEARCH_PAGE_SIZE,
            "query": {"filter": {"date_time_filter": {"created_at": {"start_at": stamp(since)}}}},
        })
    records += _pages(http, host, headers, "POST", "/v2/subscriptions/search", SUBSCRIPTIONS_DATASET, body={})
    records += _pages(http, host, headers, "GET", "/v2/bank-accounts", BANK_ACCOUNTS_DATASET)
    payout_since = now - timedelta(days=WINDOW_DAYS)
    records += _pages(http, host, headers, "GET", "/v2/payouts", PAYOUTS_DATASET, params={
        "begin_time": stamp(payout_since), "end_time": stamp(now), "sort_order": "ASC", "limit": PAGE_SIZE,
    })
    return Outcome(records)


def _pages(http, host, headers, method, path, key, *, params=None, body=None):
    seen = set()
    cursor = None
    records = []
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
        if not isinstance(page, dict) or page.get("errors"):
            raise PollError("invalid_response")
        rows = page.get(key) or []
        if not isinstance(rows, list):
            raise PollError("invalid_response")
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or not row.get("id") or row["id"] in seen:
                raise PollError("invalid_response")
            seen.add(row["id"])
            records.append(Record(key, source_id(row, index, "id"), row, scope=_location_scope(key, row)))
        following = page.get("cursor")
        if not following:
            return records
        if following == cursor:
            raise PollError("invalid_response")
        cursor = following
    raise PollError("too_many")


def _location_scope(key, row):
    """The location this object belongs to. Location-scoped datasets must name one."""
    location = row.get("location_id") if isinstance(row, dict) else None
    if key in LOCATION_DATASETS or location not in (None, ""):
        if not isinstance(location, str) or not location:
            raise PollError("missing_scope")
        return {"site": location}
    return None


def _read(http, method, url, headers, **kwargs):
    response = http.request(method, url, headers=headers, **kwargs)
    if response.status_code != 200:
        raise status_error(response)
    return response.json()
