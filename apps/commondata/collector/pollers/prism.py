"""PRISM poll: Grafana's alert read surface and the Influx ``prism_sensor`` series.

Raw ruler or provisioning JSON, Prometheus rule states, and history pages are staged. Episode
open/close derivation is not ported. Influx annotated CSV is staged as one point per device, field,
and five-minute bucket. A failure on one side does not drop rows the other side already read.
The sensor cursor advances only when the whole poll settles.

Grafana is bound by a folder-qualified group (``<folder>/PRISM Alerts``) or by stable rule ids
on ``target_scope.project``. The folder is the ruler key and the states ``file``, or the
provisioning ``folderUID``. The group name alone is not a binding: every airport folder reuses
``PRISM Alerts``. The same binding selects rules, states, and history. The Influx bucket is the
other project value and is not a Grafana selector. With no folder or rule id, Grafana is not read.
"""
import csv
import re
from datetime import datetime, timedelta, timezone

from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.stage import Outcome, Record

from apps.commondata.collector.scope import scope_values

from .common import base_url, setting

RULER_PATH = "/api/ruler/grafana/api/v1/rules"
PROVISIONING_PATH = "/api/v1/provisioning/alert-rules"
STATES_PATH = "/api/prometheus/grafana/api/v1/rules"
HISTORY_PATH = "/api/v1/rules/history"
FIELDS = ("LOW_LOC", "LOC_POWER", "LOW_GLS", "GLS_POWER", "LOW_DME", "DME_POWER")
MEASUREMENT = "prism_sensor"
MAX_ROWS = 100_000
HISTORY_LIMIT = 100
PAGE_CAP = 20
BUCKET_SECONDS = 300
RETENTION_DAYS = 7
_BUCKET = re.compile(r"[A-Za-z0-9_.-]+")
_ORG_ID = re.compile(r"[0-9a-f]{16}")


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, target_scope=None):
    influx_ready = _ready(credentials, settings, "INFLUX_PRISM_READ_TOKEN", "INFLUX_URL", "INFLUX_ORG", "INFLUX_PRISM_BUCKET")
    grafana_ready = _ready(credentials, settings, "GRAFANA_READ_TOKEN", "GRAFANA_URL")
    if not influx_ready and not grafana_ready:
        raise NotConfigured()
    records = []
    failed = False
    error_class = None
    cursor = None
    projects = scope_values(target_scope, "project")
    if influx_ready:
        influx_records, cursor, influx_error = _influx(http, credentials, settings, now, state_cursor, projects)
        records.extend(influx_records)
        if influx_error:
            failed, error_class = True, influx_error
    if grafana_ready:
        grafana_records, grafana_error = _grafana(http, credentials, settings, now, projects)
        records.extend(grafana_records)
        if grafana_error:
            failed, error_class = True, grafana_error
    return Outcome(records, cursor=None if failed else cursor, failed=failed, error_class=error_class)


def _ready(credentials, settings, credential, *names):
    if not str((credentials or {}).get(credential) or "").strip():
        return False
    return all(setting(settings, name) for name in names)


def _bind(records, project):
    for record in records:
        record.scope = {"project": project}
    return records


def _influx(http, credentials, settings, now, state_cursor, projects):
    bucket = setting(settings, "INFLUX_PRISM_BUCKET")
    if not _BUCKET.fullmatch(bucket):
        raise PollError("invalid_settings")
    if projects and bucket not in projects:
        refused = [Record("influx_readings", "window", state="failed", error_class="out_of_scope", scope={"project": bucket})]
        return refused, None, "out_of_scope"
    org = setting(settings, "INFLUX_ORG")
    root = base_url(setting(settings, "INFLUX_URL")).rstrip("/")
    headers = {
        "Authorization": f"Token {credentials['INFLUX_PRISM_READ_TOKEN']}",
        "Content-Type": "application/vnd.flux",
        "Accept": "application/csv",
        "User-Agent": "agora-collector/1",
    }
    params = {"orgID": org} if _ORG_ID.fullmatch(org) else {"org": org}
    newest_query = (
        f'from(bucket: "{bucket}") |> range(start: -24h) '
        f'|> filter(fn: (r) => r._measurement == "{MEASUREMENT}") '
        '|> group() |> sort(columns: ["_time"]) |> last()'
    )
    start = _read_start(now, state_cursor)
    wanted = " or ".join(f'r._field == "{field}"' for field in FIELDS)
    readings_query = (
        f'from(bucket: "{bucket}") |> range(start: {_stamp(start)}) '
        f'|> filter(fn: (r) => r._measurement == "{MEASUREMENT}" and ({wanted})) '
        "|> window(every: 5m) |> last() |> window(every: inf) |> group() |> sort(columns: [\"_time\"])"
    )
    records = []
    error = None
    try:
        newest = _parse_newest(_flux(http, root, headers, params, newest_query))
        records.append(Record("influx_newest", "newest", newest or {"empty": True}))
    except PollError as exc:
        error = exc.error_class
        records.append(Record("influx_newest", "newest", state="failed", error_class=exc.error_class))
    try:
        readings, skipped = _parse_readings(_flux(http, root, headers, params, readings_query))
    except PollError as exc:
        records.append(Record("influx_readings", "window", state="failed", error_class=exc.error_class))
        return _bind(records, bucket), None, exc.error_class
    prune_before = now - timedelta(days=RETENTION_DAYS)
    records.append(Record("influx_readings", "window", {"start": _stamp(start), "count": len(readings), "skipped": skipped}))
    newest_stamp = None
    for point in readings:
        observed = point["time"]
        bucket_at = datetime.fromtimestamp(int(observed.timestamp()) // BUCKET_SECONDS * BUCKET_SECONDS, tz=timezone.utc)
        records.append(Record(
            "prism_sensor", f"{point['device']}/{point['field']}/{_stamp(bucket_at)}",
            {"device": point["device"], "field": point["field"], "value": point["value"], "time": _stamp(observed)},
            observed_at=observed, prune_before=prune_before,
        ))
        if newest_stamp is None or observed > newest_stamp:
            newest_stamp = observed
    cursor = {"readings_through": _stamp(newest_stamp)} if newest_stamp else {"readings_through": _stamp(start)}
    return _bind(records, bucket), cursor, error


def _grafana(http, credentials, settings, now, projects):
    bucket = setting(settings, "INFLUX_PRISM_BUCKET") or ""
    folders, rule_ids = _grafana_selectors(projects, bucket)
    if not folders and not rule_ids:
        return [], None
    root = base_url(setting(settings, "GRAFANA_URL")).rstrip("/")
    headers = {
        "Authorization": f"Bearer {credentials['GRAFANA_READ_TOKEN']}",
        "Accept": "application/json",
        "User-Agent": "agora-collector/1",
    }
    scope = {"project": _bound_project(folders, rule_ids)}
    records = []
    error = None
    try:
        rules, source = _rules(http, root, headers)
    except PollError as exc:
        return [Record("grafana_rules", "poll", state="failed", error_class=exc.error_class, scope=scope)], exc.error_class
    projected = _project_rules(rules, source, folders, rule_ids)
    if projected is None:
        records.append(Record("grafana_rules", source, state="failed", error_class="out_of_scope", scope=scope))
        projected = {}
    else:
        records.append(Record("grafana_rules", source, projected, scope=scope))
    try:
        states = _project_states(
            _json(http, root, headers, STATES_PATH), folders, set(rule_ids) | set(_prism_uids(projected, source)),
        )
    except PollError as exc:
        error = exc.error_class
        records.append(Record("grafana_states", "prometheus", state="failed", error_class=exc.error_class, scope=scope))
        states = None
    if states is None and error is None:
        error = "out_of_scope"
        records.append(Record("grafana_states", "prometheus", state="failed", error_class="out_of_scope", scope=scope))
    elif states is not None:
        records.append(Record("grafana_states", "prometheus", states, scope=scope))
    end = now
    start = now - timedelta(days=7)
    for uid in _prism_uids(projected, source):
        window_end = end
        for page in range(PAGE_CAP):
            try:
                body = _json(http, root, headers, HISTORY_PATH, params={
                    "ruleUID": uid, "from": int(start.timestamp()), "to": int(window_end.timestamp()), "limit": HISTORY_LIMIT,
                })
            except PollError as exc:
                error = exc.error_class
                records.append(Record("grafana_history", f"{uid}:{page}", state="failed", error_class=exc.error_class, scope=scope))
                break
            records.append(Record("grafana_history", f"{uid}:{page}", body if isinstance(body, dict) else {"empty": True}, scope=scope))
            stamps = _history_stamps(body)
            if stamps is None:
                error = "TruncatedHistory"
                records.append(Record("grafana_history", f"{uid}:truncated", state="failed", error_class="TruncatedHistory", scope=scope))
                break
            if len(stamps) < HISTORY_LIMIT:
                break
            oldest = min(stamps)
            step = datetime.fromtimestamp(oldest / 1000, tz=timezone.utc).replace(microsecond=0) + timedelta(seconds=1)
            if int(step.timestamp()) >= int(window_end.timestamp()):
                error = "TruncatedHistory"
                records.append(Record("grafana_history", f"{uid}:truncated", state="failed", error_class="TruncatedHistory", scope=scope))
                break
            window_end = step
        else:
            error = "TruncatedHistory"
            records.append(Record("grafana_history", f"{uid}:truncated", state="failed", error_class="TruncatedHistory", scope=scope))
    return records, error


def _grafana_selectors(projects, bucket):
    """(folder, group) pairs and rule ids. The bucket is not a selector. A bare group name is not either."""
    folders, rule_ids = [], []
    for value in projects:
        if not value or value == bucket:
            continue
        if "/" in value:
            folder, group = value.split("/", 1)
            if folder and group:
                folders.append((folder, group))
            continue
        rule_ids.append(value)
    return folders, rule_ids


def _bound_project(folders, rule_ids):
    if folders:
        folder, group = folders[0]
        return f"{folder}/{group}"
    return rule_ids[0]


def _project_rules(body, source, folders, rule_ids):
    """Keep the bound folder's group, or the bound rule ids. A shared group name in another folder is not staged."""
    folder_set, uid_set = set(folders), set(rule_ids)
    if source == "ruler" and isinstance(body, dict):
        projected = {}
        for folder, items in body.items():
            if not isinstance(items, list):
                continue
            kept = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                if (folder, item.get("name")) in folder_set:
                    kept.append(item)
                    continue
                rules = [rule for rule in (item.get("rules") or []) if _ruler_uid(rule) in uid_set]
                if rules:
                    kept.append({**item, "rules": rules})
            if kept:
                projected[folder] = kept
        return projected
    if source == "provisioning" and isinstance(body, list):
        kept = []
        for item in body:
            if not isinstance(item, dict):
                continue
            uid = item.get("uid")
            if (item.get("folderUID"), item.get("ruleGroup")) in folder_set or (isinstance(uid, str) and uid in uid_set):
                kept.append(item)
        return kept
    return None


def _ruler_uid(rule):
    alert = rule.get("grafana_alert") if isinstance(rule, dict) else None
    uid = alert.get("uid") if isinstance(alert, dict) else None
    return uid if isinstance(uid, str) and uid else None


def _project_states(body, folders, uids):
    if not isinstance(body, dict):
        return None
    data = body.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        return None
    folder_set = set(folders)
    kept = []
    for group in data["groups"]:
        if not isinstance(group, dict):
            continue
        rules = group.get("rules") if isinstance(group.get("rules"), list) else []
        folder = group.get("file") if isinstance(group.get("file"), str) else ""
        if (folder, group.get("name")) in folder_set:
            kept.append(group)
            continue
        matched = [rule for rule in rules if isinstance(rule, dict) and rule.get("uid") in uids]
        if matched:
            kept.append({**group, "rules": matched})
    return {"data": {**{key: value for key, value in data.items() if key != "groups"}, "groups": kept}}


def _rules(http, root, headers):
    response = http.request("GET", root + RULER_PATH, headers=headers)
    if response.status_code in (403, 404):
        return _json(http, root, headers, PROVISIONING_PATH), "provisioning"
    if response.status_code != 200:
        raise PollError(f"HTTP_{response.status_code}")
    return response.json(), "ruler"


def _json(http, root, headers, path, params=None):
    response = http.request("GET", root + path, headers=headers, params=params)
    if response.status_code != 200:
        raise PollError(f"HTTP_{response.status_code}")
    return response.json()


def _prism_uids(body, source):
    uids = []
    if source == "ruler" and isinstance(body, dict):
        for groups in body.values():
            if not isinstance(groups, list):
                continue
            for group in groups:
                if not isinstance(group, dict):
                    continue
                for rule in group.get("rules") or []:
                    uid = _ruler_uid(rule)
                    if uid:
                        uids.append(uid)
    if source == "provisioning" and isinstance(body, list):
        for rule in body:
            if isinstance(rule, dict) and isinstance(rule.get("uid"), str) and rule["uid"]:
                uids.append(rule["uid"])
    return uids


def _history_stamps(body):
    if not isinstance(body, dict):
        return None
    data = body.get("data")
    if not isinstance(data, dict) or "values" not in data:
        return None
    values = data.get("values")
    if not values:
        return []
    if not isinstance(values, list) or not values or not isinstance(values[0], list):
        return None
    stamps = [item for item in values[0] if isinstance(item, (int, float)) and not isinstance(item, bool)]
    if len(stamps) != len(values[0]):
        return None
    return stamps


def _flux(http, root, headers, params, query):
    response = http.request("POST", f"{root}/api/v2/query", headers=headers, params=params, data=query)
    if response.status_code != 200:
        raise PollError(f"HTTP_{response.status_code}")
    return response.text


def _parse_newest(text):
    rows = _csv_rows(text)
    if not rows:
        return None
    row = rows[-1]
    when = _time(row.get("_time"))
    return {"time": _stamp(when), "field": row.get("_field") or "", "device": row.get("devicename") or ""}


def _parse_readings(text):
    rows = _csv_rows(text)
    if len(rows) > MAX_ROWS:
        raise PollError("invalid_response")
    points, skipped = [], 0
    for row in rows:
        if row.get("_field") not in FIELDS or not row.get("devicename"):
            skipped += 1
            continue
        try:
            value = float(row["_value"])
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        if value != value or value in (float("inf"), float("-inf")):
            skipped += 1
            continue
        try:
            when = _time(row.get("_time"))
        except PollError:
            raise
        points.append({"time": when, "field": row["_field"], "device": row["devicename"], "value": value})
    return points, skipped


def _csv_rows(text):
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    if not lines:
        return []
    try:
        rows = list(csv.reader(lines))
    except csv.Error:
        raise PollError("invalid_response") from None
    header = None
    parsed = []
    for row in rows:
        if "result" in row[:2] and "_time" in row:
            if "error" in row:
                raise PollError("invalid_response")
            header = row
            continue
        if header is None or len(row) != len(header) or "_time" not in header:
            raise PollError("invalid_response")
        parsed.append(dict(zip(header, row)))
    if header is None and rows:
        raise PollError("invalid_response")
    return parsed


def _time(value):
    try:
        when = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise PollError("invalid_response") from None
    if when.tzinfo is None:
        raise PollError("invalid_response")
    return when.astimezone(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_start(now, cursor):
    floor = now - timedelta(days=1)
    stamp = cursor.get("readings_through") if isinstance(cursor, dict) else None
    if not stamp:
        return floor
    try:
        newest = datetime.fromisoformat(stamp)
    except ValueError:
        return floor
    if newest.tzinfo is None:
        newest = newest.replace(tzinfo=timezone.utc)
    return max(floor, newest - timedelta(hours=1))
