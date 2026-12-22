"""Read-only Square poll. GET lists and two POST searches. The demo twin is not polled.

List payments and list payouts treat an omitted ``begin_time`` as now minus one year, and an
omitted ``location_id`` as the seller's main location. Search orders will not run without
location ids. None of those defaults is an owner-recorded intake subset. This poll reads every
location ``/v2/locations`` returns, including inactive ones, stages each location object, and
asks each location for payments and payouts from ``OPEN_BEGIN`` through now (an omitted
``end_time``). Orders are searched for those same ids, in chunks of ten, with no date filter.
Customers, subscriptions, and bank accounts stay unfiltered merchant lists. Hitting the page
cap raises ``PollError("too_many")`` instead of returning a partial catalog.

A location's id is its site. A payment, order, subscription, or payout declares its
``location_id`` as the site. An object that names no location stays untagged. A location-scoped
object with no location is rejected. Staging keeps every returned row; the integration's org
node, domain, and public flag decide who can read it.
"""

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
# Earlier than any Square payment. Sent so the list endpoints do not apply their one-year default.
OPEN_BEGIN = "1970-01-01T00:00:00Z"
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
    locations = _locations(http, host, headers)
    location_ids = [record.scope["site"] for record in locations]
    history = {"begin_time": OPEN_BEGIN, "sort_order": "ASC", "limit": PAGE_SIZE}
    records = list(locations)
    records += _pages(http, host, headers, "GET", "/v2/customers", CUSTOMERS_DATASET, params={"limit": PAGE_SIZE})
    records += _by_location(http, host, headers, "GET", "/v2/payments", PAYMENTS_DATASET, location_ids, params=history)
    records += _orders(http, host, headers, location_ids)
    records += _pages(http, host, headers, "POST", "/v2/subscriptions/search", SUBSCRIPTIONS_DATASET, body={})
    records += _pages(http, host, headers, "GET", "/v2/bank-accounts", BANK_ACCOUNTS_DATASET)
    records += _by_location(http, host, headers, "GET", "/v2/payouts", PAYOUTS_DATASET, location_ids, params=history)
    return Outcome(records)


def _locations(http, host, headers):
    """Every location the credential can see, kept as its own record. A bad row fails the poll."""
    page = _read(http, "GET", host + "/v2/locations", headers)
    if not isinstance(page, dict) or page.get("errors"):
        raise PollError("invalid_response")
    rows = page.get("locations") or []
    if not isinstance(rows, list):
        raise PollError("invalid_response")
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
            LOCATIONS_DATASET, source_id(row, index, "id"), row, scope={"site": identity},
        ))
    return records


def _by_location(http, host, headers, method, path, dataset, locations, *, params):
    """One complete read per location. No locations means the endpoint's own default location."""
    records = []
    for location in locations or [None]:
        query = dict(params)
        if location is not None:
            query["location_id"] = location
        records += _pages(http, host, headers, method, path, dataset, params=query)
    return records


def _orders(http, host, headers, locations):
    """Search every account location. The endpoint rejects an empty location list."""
    records = []
    for start in range(0, len(locations), LOCATIONS_PER_SEARCH):
        records += _pages(http, host, headers, "POST", "/v2/orders/search", ORDERS_DATASET, body={
            "location_ids": locations[start:start + LOCATIONS_PER_SEARCH],
            "limit": SEARCH_PAGE_SIZE,
        })
    return records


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
