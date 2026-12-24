"""Read-only Google Analytics 4 poll. The Data API ``runReport`` is the read.

``GA_PROPERTY_IDS`` is a setting and is never given a default. ``GOOGLE_APPLICATION_CREDENTIALS``
holds service-account JSON. Direct legacy callers can still supply a file path. Neither a property id nor a key is seeded. The
access token and the private key stay in memory and join the persistence guard.

Each property is bound to ``target_scope.account``. An empty binding keeps none of its rows.
A property that fails is recorded on its own. The others are still staged. The host-name report
Moab used only as a label is staged with the three traffic reports.
"""
import json
import re
from datetime import datetime, timezone

import jwt

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials, require_setting

SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REPORT_URL = "https://analyticsdata.googleapis.com/v1beta/properties/{property_id}:runReport"
PROPERTY_ID = re.compile(r"[0-9]{1,20}")
WINDOW_DAYS = 28
ROW_LIMIT = 20
RANGE = [{"startDate": f"{WINDOW_DAYS}daysAgo", "endDate": "yesterday"}]
REPORTS = (
    ("host_name", ("hostName",), ("sessions",), {"metric": {"metricName": "sessions"}, "desc": True}, 1),
    ("daily_traffic", ("date",), ("sessions", "totalUsers"), {"dimension": {"dimensionName": "date"}}, 100),
    ("top_page", ("pagePath",), ("screenPageViews", "totalUsers"), {"metric": {"metricName": "screenPageViews"}, "desc": True}, ROW_LIMIT),
    ("traffic_source", ("sessionSource", "sessionMedium"), ("sessions", "totalUsers"), {"metric": {"metricName": "sessions"}, "desc": True}, ROW_LIMIT),
)
PROPERTY_FAILURE = "property"
DATASETS = frozenset(kind for kind, *_rest in REPORTS) | {PROPERTY_FAILURE}
FAILURE_MARKERS = dict.fromkeys((kind for kind, *_rest in REPORTS), PROPERTY_FAILURE)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, allow_legacy_path=True):
    require_credentials(credentials, "GOOGLE_APPLICATION_CREDENTIALS")
    ids = _property_ids(require_setting(settings, "GA_PROPERTY_IDS"))
    email, private_key = _key(credentials["GOOGLE_APPLICATION_CREDENTIALS"], allow_legacy_path=allow_legacy_path)
    observed = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    try:
        token, assertion = _access_token(http, email, private_key, observed)
    except PollError as exc:
        propagate_throttle(exc)
        return Outcome(_failed(ids, exc.error_class), failed=True, error_class=exc.error_class, secrets=[private_key])
    records = []
    failed = False
    error_class = None
    for property_id in ids:
        try:
            records.extend(_property(http, token, property_id))
        except PollError as exc:
            propagate_throttle(exc)
            records.append(Record(PROPERTY_FAILURE, property_id, state="failed", error_class=exc.error_class, scope={"account": property_id}))
            failed, error_class = True, exc.error_class
    return Outcome(records, failed=failed, error_class=error_class, secrets=[private_key, token, assertion])


def _property_ids(raw):
    ids = list(dict.fromkeys(part.strip() for part in str(raw).split(",") if part.strip()))
    if not ids or any(PROPERTY_ID.fullmatch(property_id) is None for property_id in ids):
        raise PollError("invalid_settings")
    return ids


def parse_service_account(value):
    document = json.loads(value)
    if not isinstance(document, dict) or document.get("type") != "service_account":
        raise ValueError
    email, private_key = document.get("client_email"), document.get("private_key")
    if not all(isinstance(item, str) and item.strip() for item in (email, private_key)):
        raise ValueError
    return email, private_key


def _key(value, *, allow_legacy_path):
    try:
        if allow_legacy_path and not value.lstrip().startswith("{"):
            with open(value, encoding="utf-8") as handle:
                value = handle.read()
        return parse_service_account(value)
    except (OSError, ValueError, TypeError):
        raise PollError("invalid_settings") from None


def _access_token(http, email, private_key, now):
    issued = int(now.timestamp())
    try:
        assertion = jwt.encode(
            {"iss": email, "scope": SCOPE, "aud": TOKEN_URL, "iat": issued, "exp": issued + 3600},
            private_key, algorithm="RS256",
        )
    except (ValueError, TypeError, jwt.PyJWTError):
        raise PollError("invalid_settings") from None
    if not isinstance(assertion, str):
        assertion = assertion.decode()
    response = http.request(
        "POST", TOKEN_URL,
        data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        headers={"Accept": "application/json"},
    )
    if response.status_code != 200:
        raise status_error(response)
    try:
        token = response.json()["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError
    except (PollError, ValueError, KeyError, TypeError):
        raise PollError("invalid_response") from None
    return token, assertion


def _property(http, token, property_id):
    records = []
    for kind, dimensions, metrics, order, limit in REPORTS:
        for index, row in enumerate(_report(http, token, property_id, dimensions, metrics, order, limit)):
            records.append(Record(kind, _source(kind, property_id, row, index), row, scope={"account": property_id}, snapshot=True))
    return records


def _source(kind, property_id, row, index):
    dimensions = row["dimensions"]
    if kind == "daily_traffic":
        return f"{property_id}:{dimensions['date']}"
    if kind == "top_page":
        return f"{property_id}:{dimensions['pagePath']}:{index}"
    if kind == "traffic_source":
        return f"{property_id}:{dimensions['sessionSource']}:{dimensions['sessionMedium']}:{index}"
    return f"{property_id}:{dimensions['hostName']}:{index}"


def _report(http, token, property_id, dimensions, metrics, order, limit):
    body = {
        "dateRanges": RANGE,
        "dimensions": [{"name": name} for name in dimensions],
        "metrics": [{"name": name} for name in metrics],
        "orderBys": [order],
        "limit": limit,
    }
    response = http.request(
        "POST", REPORT_URL.format(property_id=property_id), json=body,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    if response.status_code != 200:
        raise status_error(response)
    payload = response.json()
    rows = payload.get("rows", []) if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) > limit:
        raise PollError("invalid_response")
    parsed = []
    for row in rows:
        try:
            dims, mets = row["dimensionValues"], row["metricValues"]
            if len(dims) != len(dimensions) or len(mets) != len(metrics):
                raise ValueError
            values = [item["value"] for item in dims]
            numbers = [int(item["value"]) for item in mets]
            if not all(isinstance(value, str) for value in values) or min(numbers, default=0) < 0:
                raise ValueError
            if "date" in dimensions:
                datetime.strptime(values[dimensions.index("date")], "%Y%m%d")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise PollError("invalid_response") from None
        parsed.append({
            "property_id": property_id,
            "dimensions": dict(zip(dimensions, values)),
            "metrics": dict(zip(metrics, numbers)),
        })
    return parsed


def _failed(ids, error_class):
    return [Record(PROPERTY_FAILURE, property_id, state="failed", error_class=error_class, scope={"account": property_id}) for property_id in ids]
