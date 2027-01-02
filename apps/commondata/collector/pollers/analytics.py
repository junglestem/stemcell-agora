"""Read-only Google Analytics 4 poll. Uses Data API reports and property metadata.

``GA_PROPERTY_IDS`` is a setting and is never given a default. ``GOOGLE_APPLICATION_CREDENTIALS``
holds service-account JSON. Direct legacy callers can still supply a file path. Neither a
property ID nor a key is seeded. Credentials stay in memory and join the persistence guard.

Configured properties are queried across the full reporting history. Each record carries
its property scope. Report and metadata failures are isolated so successful reads still stage.
"""
import json
import re
from datetime import date, datetime, timezone
from time import monotonic

import jwt

from apps.commondata.collector.budget import note_secrets
from apps.commondata.collector.errors import BudgetExhausted, PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record
from apps.commondata.collector.window import cutoff

from .common import require_credentials, require_setting

SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
PROPERTY_URL = "https://analyticsdata.googleapis.com/v1beta/properties/{property_id}"
PROPERTY_ID = re.compile(r"[0-9]{1,20}")
PAGE_SIZE = 1000
REPORTS = (
    ("host_name", ("hostName",), ("sessions",)),
    ("daily_traffic", ("date",), ("sessions", "totalUsers")),
    ("top_page", ("pagePath",), ("screenPageViews", "totalUsers")),
    ("traffic_source", ("sessionSource", "sessionMedium"), ("sessions", "totalUsers")),
    ("event", ("eventName",), ("eventCount", "totalUsers")),
)
COHORT_FIELDS = frozenset({
    "cohort", "cohortNthDay", "cohortNthWeek", "cohortNthMonth",
    "cohortActiveUsers", "cohortTotalUsers",
})
PROPERTY_FAILURE = "property"
DATASETS = frozenset(kind for kind, *_rest in REPORTS) | {
    PROPERTY_FAILURE, "report_page", "report_metadata",
}
FAILURE_MARKERS = dict.fromkeys(DATASETS - {PROPERTY_FAILURE}, PROPERTY_FAILURE)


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
    note_secrets(private_key, token, assertion)
    records = []
    floor = cutoff(now).date().isoformat()
    plan = dict(state_cursor) if isinstance(state_cursor, dict) else {}
    if plan.get("properties") != ids or plan.get("window_start") != floor:
        plan = {"properties": ids, "window_start": floor}
    error_class = plan.get("sweep_error")
    pending = ids[ids.index(plan["property"]):] if plan.get("property") in ids else ids
    for property_id in pending:
        if plan.get("property") != property_id:
            plan = {"properties": ids, "property": property_id, "sweep_error": error_class, "window_start": floor}
        try:
            error = _property(http, token, property_id, records, plan)
        except BudgetExhausted:
            failure = plan.get("error") or error_class
            if failure:
                records.append(Record(PROPERTY_FAILURE, property_id, state="failed", error_class=failure,
                                      scope={"account": property_id}))
                return Outcome(records, failed=True, error_class=failure, secrets=[private_key, token, assertion])
            return Outcome(records, cursor=plan, partial=True, budget_limited=True,
                           secrets=[private_key, token, assertion])
        if error:
            records.append(Record(PROPERTY_FAILURE, property_id, state="failed", error_class=error,
                                  scope={"account": property_id}))
            error_class = error
    return Outcome(records, cursor={}, failed=bool(error_class), error_class=error_class,
                   secrets=[private_key, token, assertion])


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


def _property(http, token, property_id, records, plan):
    scope = {"account": property_id}
    if "reports" not in plan:
        reports = list(REPORTS)
        try:
            metadata = _read(http, token, property_id, "/metadata")
            reports.extend(_metadata_reports(metadata))
            records.append(Record("report_metadata", property_id, metadata, scope=scope, snapshot=True))
        except PollError as exc:
            propagate_throttle(exc)
            plan["error"] = exc.error_class
        plan.update(reports=reports, offset=0, report_index=0)
    else:
        plan["reports"] = list(plan["reports"])

    while plan["report_index"] < len(plan["reports"]):
        kind, dimensions, metrics = plan["reports"][plan["report_index"]]
        # A saved sweep can still contain reports generated before cohort fields were excluded.
        if not COHORT_FIELDS.isdisjoint((*dimensions, *metrics)):
            plan["report_index"] += 1
            plan["offset"] = 0
            continue
        try:
            _report(http, token, property_id, kind, dimensions, metrics, plan, records)
        except PollError as exc:
            propagate_throttle(exc)
            if kind == "breakdown" and exc.error_class == "HTTP_400" and plan["offset"] == 0 and tuple(metrics) == ("eventCount",):
                try:
                    alternatives = _compatible_metrics(http, token, property_id, dimensions)
                except PollError as compatibility_error:
                    propagate_throttle(compatibility_error)
                    alternatives = []
                if alternatives:
                    plan["reports"][plan["report_index"]] = (kind, dimensions, (alternatives[0],))
                    continue
            plan["error"] = exc.error_class
        plan["report_index"] += 1
        plan["offset"] = 0
    return plan.get("error")


def _metadata_reports(metadata):
    """Read non-cohort metrics as totals and non-cohort dimensions as breakdowns.

    A dimension can be incompatible with eventCount. The poll consults the
    compatibility API on a rejected breakdown and tries an alternate metric.
    """
    try:
        dimensions = tuple(dict.fromkeys(item["apiName"] for item in metadata["dimensions"]))
        metrics = tuple(dict.fromkeys(item["apiName"] for item in metadata["metrics"]))
        if not all(isinstance(name, str) and name for name in (*dimensions, *metrics)):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise PollError("invalid_response") from None
    return [
        *(("breakdown", (name,), ("eventCount",)) for name in dimensions if name not in COHORT_FIELDS),
        *(("metric_total", (), (name,)) for name in metrics if name not in COHORT_FIELDS),
    ]


def _compatible_metrics(http, token, property_id, dimensions):
    payload = _read(http, token, property_id, ":checkCompatibility", {
        "dimensions": [{"name": name} for name in dimensions],
        "compatibilityFilter": "COMPATIBLE",
    })
    try:
        names = [item["metricMetadata"]["apiName"] for item in payload["metricCompatibilities"]]
        return sorted({
            name for name in names
            if isinstance(name, str) and name and name != "eventCount" and name not in COHORT_FIELDS
        })
    except (KeyError, TypeError):
        raise PollError("invalid_response") from None


def _source(kind, property_id, row, index):
    dimensions = row["dimensions"]
    values = ":".join(dimensions.values())
    if kind == "daily_traffic":
        return f"{property_id}:{values}"
    return f"{property_id}:{values}:{index}"


def _read(http, token, property_id, suffix, body=None):
    root = PROPERTY_URL.format(property_id=property_id)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if body is None:
        response = http.request("GET", root + suffix, headers=headers)
    else:
        response = http.request("POST", root + suffix, headers=headers, json=body)
    if response.status_code != 200:
        raise status_error(response)
    payload = response.json()
    if not isinstance(payload, dict):
        raise PollError("invalid_response")
    return payload


def read_bounded(credentials, settings, *, http, now, dataset, start, end, deadline, connection=None,
                 sleep=None, page_cap=50):
    """The named report for ``[start, end]``. Nothing is staged, and no page snapshot is kept.

    ``endDate`` is the asked day. The collector poll leaves it unset and still asks for ``today``.
    """
    del connection, sleep
    if not isinstance(start, date) or not isinstance(end, date):
        raise PollError("invalid_settings")
    if end < start:
        return [], True, ""
    if monotonic() >= deadline:
        return [], False, "budget"
    require_credentials(credentials, "GOOGLE_APPLICATION_CREDENTIALS")
    ids = _property_ids(require_setting(settings, "GA_PROPERTY_IDS"))
    email, private_key = _key(credentials["GOOGLE_APPLICATION_CREDENTIALS"], allow_legacy_path=False)
    observed = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    try:
        token, _assertion = _access_token(http, email, private_key, observed)
    except BudgetExhausted:
        return [], False, "budget"
    del private_key
    wanted = [item for item in REPORTS if item[0] == dataset]
    if len(wanted) != 1:
        raise PollError("invalid_settings")
    records = []
    plan = {
        "window_start": start.isoformat(), "window_end": end.isoformat(), "live": True,
        "deadline": deadline, "page_cap": page_cap, "finished": True, "stop": "",
        "offset": 0, "pages": 0,
    }
    kind, dimensions, metrics = wanted[0]
    for property_id in ids:
        plan["offset"] = 0
        try:
            _report(http, token, property_id, kind, dimensions, metrics, plan, records)
        except BudgetExhausted:
            plan["finished"] = False
            plan["stop"] = "budget"
        if not plan["finished"]:
            break
    kept = [record for record in records if record.dataset == dataset]
    return kept, plan["finished"], plan["stop"]


def _stopped(plan):
    if not plan.get("live"):
        return False
    if monotonic() >= plan["deadline"]:
        plan["finished"] = False
        plan["stop"] = "budget"
        return True
    if plan.get("pages", 0) >= plan["page_cap"]:
        plan["finished"] = False
        plan["stop"] = "pages"
        return True
    return False


def _report(http, token, property_id, kind, dimensions, metrics, plan, records):
    scope = {"account": property_id}
    offset = plan["offset"]
    query = ",".join((*dimensions, *metrics))
    body = {
        "dateRanges": [{"startDate": plan["window_start"], "endDate": plan.get("window_end") or "today"}],
        "dimensions": [{"name": name} for name in dimensions],
        "metrics": [{"name": name} for name in metrics],
        "orderBys": [{"dimension": {"dimensionName": name}} for name in dimensions],
        "limit": PAGE_SIZE,
        "returnPropertyQuota": True,
    }
    live = bool(plan.get("live"))
    while True:
        if _stopped(plan):
            return
        payload = _read(http, token, property_id, ":runReport", {**body, "offset": offset})
        rows = payload.get("rows", [])
        count = payload.get("rowCount", offset + len(rows) if isinstance(rows, list) else 0)
        if (
            not isinstance(rows, list) or len(rows) > PAGE_SIZE
            or type(count) is not int or count < offset + len(rows)
            or (not rows and count > offset)
        ):
            raise PollError("invalid_response")
        typed = rows
        if "date" in dimensions and rows:
            date_index = dimensions.index("date")
            floor = plan["window_start"].replace("-", "")
            try:
                current_rows = [row for row in rows if row["dimensionValues"][date_index]["value"] >= floor]
            except (KeyError, IndexError, TypeError):
                raise PollError("invalid_response") from None
            payload = {**payload, "rows": current_rows}
            if live and plan.get("window_end"):
                ceiling = plan["window_end"].replace("-", "")
                try:
                    typed = [
                        row for row in rows
                        if floor <= row["dimensionValues"][date_index]["value"] <= ceiling
                    ]
                except (KeyError, IndexError, TypeError):
                    raise PollError("invalid_response") from None
        if not live:
            records.append(Record(
                "report_page", f"{property_id}:{kind}:{query}:{offset}",
                {"property_id": property_id, "report": kind, "request": {**body, "offset": offset},
                 "response": payload},
                scope=scope, snapshot=True,
            ))
        _typed_records(kind, property_id, typed if live else rows, dimensions, metrics, offset, records)
        offset += len(rows)
        plan["offset"] = offset
        if live:
            plan["pages"] = plan.get("pages", 0) + 1
        if offset >= count:
            return


def _typed_records(kind, property_id, rows, dimensions, metrics, offset, records):
    for dataset in ("host_name", "daily_traffic", "top_page", "traffic_source", "event"):
        if dataset == kind:
            for index, row in enumerate(rows, offset):
                parsed = _typed_row(property_id, row, dimensions, metrics)
                source = _source(dataset, property_id, parsed, index)
                records.append(Record(dataset, source, parsed, scope={"account": property_id}, snapshot=True))


def _typed_row(property_id, row, dimensions, metrics):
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
    return {
        "property_id": property_id,
        "dimensions": dict(zip(dimensions, values)),
        "metrics": dict(zip(metrics, numbers)),
    }


def _failed(ids, error_class):
    return [Record(PROPERTY_FAILURE, property_id, state="failed", error_class=error_class, scope={"account": property_id}) for property_id in ids]
