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

A request-budget stop stores the phase it still owes (and the page, window, or
location inside that phase). The next cycle continues there. Locations and the
newest payment window are not read again while that cursor is open. A sweep
that finishes clears the cursor.
"""

import re
from datetime import datetime, timedelta, timezone

from apps.commondata.collector.errors import BudgetExhausted, PollError, propagate_throttle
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
    plan = _resume(state_cursor)
    records = []
    budget_limited = False
    try:
        while plan["phase"] is not None:
            _run_phase(http, host, headers, now, plan, records)
    except BudgetExhausted:
        budget_limited = True
    error = plan.get("error")
    if budget_limited and error is None:
        return Outcome(records, cursor=_checkpoint(plan), budget_limited=True)
    return Outcome(records, cursor={}, failed=error is not None, error_class=error)


def _fresh():
    return {
        "phase": LOCATIONS_DATASET,
        "locations": None,
        "location": 0,
        "window": 0,
        "chunk": 0,
        "page": None,
        "accepted": 0,
        "pages": 0,
        "answered": False,
        "rows": False,
        "history_end": None,
    }


def _resume(state_cursor):
    """The open phase, or a fresh sweep when the cursor is empty or not ours."""
    if not isinstance(state_cursor, dict) or not state_cursor:
        return _fresh()
    phase = state_cursor.get("phase")
    if phase not in DATASETS:
        return _fresh()
    locations = state_cursor.get("locations")
    if locations is not None:
        if not isinstance(locations, list) or any(not isinstance(item, str) or not item for item in locations):
            return _fresh()
    elif phase != LOCATIONS_DATASET:
        return _fresh()
    page = state_cursor.get("page")
    if page is not None and (not isinstance(page, str) or not page):
        return _fresh()
    plan = _fresh()
    plan["phase"] = phase
    plan["locations"] = locations
    plan["page"] = page
    for key in ("location", "window", "chunk", "accepted", "pages"):
        value = state_cursor.get(key, 0)
        if type(value) is not int or value < 0:
            return _fresh()
        plan[key] = value
    if plan["pages"] > MAX_PAGES:
        return _fresh()
    plan["answered"] = bool(state_cursor.get("answered"))
    plan["rows"] = bool(state_cursor.get("rows"))
    history_end = state_cursor.get("history_end")
    if history_end is not None:
        if not isinstance(history_end, str):
            return _fresh()
        try:
            plan["history_end"] = datetime.strptime(history_end, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return _fresh()
    return plan


def _checkpoint(plan):
    locations = plan["locations"]
    return {
        "phase": plan["phase"],
        "locations": None if locations is None else list(locations),
        "location": plan["location"],
        "window": plan["window"],
        "chunk": plan["chunk"],
        "page": plan["page"],
        "accepted": plan["accepted"],
        "pages": plan["pages"],
        "answered": bool(plan["answered"]),
        "rows": bool(plan["rows"]),
        "history_end": None if plan["history_end"] is None else plan["history_end"].strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _reset_page(plan):
    plan["page"] = None
    plan["accepted"] = 0
    plan["pages"] = 0


def _advance(plan):
    """The phase is done. The next cycle, or the rest of this one, starts at the next dataset."""
    index = DATASETS.index(plan["phase"])
    plan["phase"] = DATASETS[index + 1] if index + 1 < len(DATASETS) else None
    plan["location"] = 0
    plan["window"] = 0
    plan["chunk"] = 0
    plan["answered"] = False
    plan["rows"] = False
    plan["history_end"] = None
    _reset_page(plan)


def _run_phase(http, host, headers, now, plan, records):
    phase = plan["phase"]
    if phase == LOCATIONS_DATASET:
        _locations(http, host, headers, plan, records)
    elif phase == CUSTOMERS_DATASET:
        _simple(http, host, headers, plan, records, "POST", "/v2/customers/search", CUSTOMERS_DATASET, body={
            "limit": PAGE_SIZE, "count": True,
        })
    elif phase == PAYMENTS_DATASET:
        _history(http, host, headers, "/v2/payments", PAYMENTS_DATASET, now, plan, records)
    elif phase == ORDERS_DATASET:
        _orders(http, host, headers, plan, records)
    elif phase == SUBSCRIPTIONS_DATASET:
        _simple(http, host, headers, plan, records, "POST", "/v2/subscriptions/search", SUBSCRIPTIONS_DATASET, body={})
    elif phase == BANK_ACCOUNTS_DATASET:
        _simple(http, host, headers, plan, records, "GET", "/v2/bank-accounts", BANK_ACCOUNTS_DATASET)
    elif phase == PAYOUTS_DATASET:
        _history(http, host, headers, "/v2/payouts", PAYOUTS_DATASET, now, plan, records)
    else:
        _advance(plan)


def _mark_rows(plan, rows):
    if rows:
        plan["rows"] = True


def _finish_dataset(dataset, plan, records):
    """A finished phase with no row and no refusal is answered-empty. Rows already staged stay rows."""
    if plan["answered"] and not plan["rows"]:
        records.append(Record(dataset, "poll", {"data": []}, empty=True))
    _advance(plan)


def _locations(http, host, headers, plan, records):
    """Every location the credential can see, kept as its own record. A bad row fails the poll."""
    page = _read(http, "GET", host + "/v2/locations", headers)
    if not isinstance(page, dict):
        raise PollError("invalid_response")
    rows = _rows(page, "locations")
    built = []
    seen = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise PollError("invalid_response")
        identity = row.get("id")
        if not isinstance(identity, str) or not identity or identity in seen:
            raise PollError("invalid_response")
        seen.add(identity)
        built.append(Record(
            LOCATIONS_DATASET, source_id(row, index, "id"), row, scope={"site": identity}, snapshot=True,
        ))
    if built:
        records.extend(built)
        plan["rows"] = True
    else:
        records.append(Record(LOCATIONS_DATASET, "poll", {"data": []}, empty=True))
    plan["locations"] = [record.scope["site"] for record in built]
    plan["answered"] = True
    _advance(plan)


def _history(http, host, headers, path, dataset, now, plan, records):
    """One complete read per location, newest window first. No locations uses the default location."""
    locations = plan["locations"] if plan["locations"] else [None]
    # The walk stays on the clock that opened it. A later cycle's ``now`` would
    # slide every window forward and skip the slice this cursor still owes.
    if plan["history_end"] is None:
        plan["history_end"] = now.astimezone(timezone.utc)
    windows = _windows(plan["history_end"])
    seen = set()
    while plan["location"] < len(locations):
        if plan["window"] >= len(windows):
            plan["location"] += 1
            plan["window"] = 0
            _reset_page(plan)
            continue
        location = locations[plan["location"]]
        begin, end = windows[plan["window"]]
        params = {"begin_time": begin, "end_time": end, "sort_order": "ASC", "limit": PAGE_SIZE}
        if location is not None:
            params["location_id"] = location
        window_rows = []
        try:
            _pages(http, host, headers, "GET", path, dataset, params=params, seen=seen, plan=plan, sink=window_rows)
        except BudgetExhausted:
            _mark_rows(plan, window_rows)
            records.extend(window_rows)
            raise
        except PollError as exc:
            propagate_throttle(exc)
            if exc.error_class == "too_many":
                raise
            if plan["window"] and exc.error_class in TIME_FLOOR:
                plan["location"] += 1
                plan["window"] = 0
                _reset_page(plan)
                continue
            plan["error"] = exc.error_class
            records.append(Record(dataset, "poll", state="failed", error_class=exc.error_class))
            plan["rows"] = True
            _advance(plan)
            return
        _mark_rows(plan, window_rows)
        records.extend(window_rows)
        plan["answered"] = True
        plan["window"] += 1
        _reset_page(plan)
    _finish_dataset(dataset, plan, records)


def _orders(http, host, headers, plan, records):
    """Search every account location, every order state. The endpoint rejects an empty location list."""
    locations = plan["locations"] or []
    if not locations:
        _advance(plan)
        return
    query = {
        "filter": {"state_filter": {"states": list(ORDER_STATES)}},
        "sort": {"sort_field": "CREATED_AT", "sort_order": "DESC"},
    }
    while plan["chunk"] * LOCATIONS_PER_SEARCH < len(locations):
        start = plan["chunk"] * LOCATIONS_PER_SEARCH
        _one(http, host, headers, "POST", "/v2/orders/search", ORDERS_DATASET, plan=plan, sink=records, body={
            "location_ids": locations[start:start + LOCATIONS_PER_SEARCH],
            "limit": SEARCH_PAGE_SIZE,
            "query": query,
        })
        plan["chunk"] += 1
        _reset_page(plan)
    plan["answered"] = True
    _finish_dataset(ORDERS_DATASET, plan, records)


def _simple(http, host, headers, plan, records, method, path, dataset, *, params=None, body=None):
    _one(http, host, headers, method, path, dataset, plan=plan, sink=records, params=params, body=body)
    plan["answered"] = True
    _finish_dataset(dataset, plan, records)


def _one(http, host, headers, method, path, dataset, *, plan, sink, params=None, body=None):
    """One call. A refusal is that dataset's failed record. Pages already read stay on a budget stop."""
    local = []
    try:
        _pages(http, host, headers, method, path, dataset, params=params, body=body, plan=plan, sink=local)
    except BudgetExhausted:
        _mark_rows(plan, local)
        sink.extend(local)
        raise
    except PollError as exc:
        propagate_throttle(exc)
        if exc.error_class == "too_many":
            raise
        plan["error"] = exc.error_class
        sink.append(Record(dataset, "poll", state="failed", error_class=exc.error_class))
        plan["rows"] = True
        return
    _mark_rows(plan, local)
    sink.extend(local)


def _pages(http, host, headers, method, path, key, *, plan, sink, params=None, body=None, seen=None):
    """Read the page ``plan`` still owes. The cursor moves only after that page is valid."""
    seen = set() if seen is None else seen
    total = None
    while plan["pages"] < MAX_PAGES:
        cursor = plan["page"]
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
        page_records = []
        settled = 0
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
                page_records.append(Record(key, identity, state="failed", error_class=scope_error))
                continue
            page_records.append(Record(key, source_id(row, index, "id"), row, scope=scope, snapshot=True))
            settled += 1
        plan["pages"] += 1
        plan["accepted"] += settled
        sink.extend(page_records)
        following = page.get("cursor")
        if not following:
            if total is not None and total != plan["accepted"]:
                raise PollError("invalid_response")
            plan["page"] = None
            return
        if following == cursor or not isinstance(following, str):
            raise PollError("invalid_response")
        plan["page"] = following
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
