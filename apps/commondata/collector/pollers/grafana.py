"""Grafana poll: every folder, dashboard, alert, silence, and annotation the token can read.

The token is the gate. A project allow-list is not a staging cut: GrafanaCloud and
PRISM Dashboards are stored with the airport folders. Airport identity is an explicit
label when Grafana sent one, otherwise the folder title, otherwise the rule name.
Read-time filters narrow what Analytics shows.

Influx is not read. That intake stays cut.

History walks from the unix epoch. A page that does not move the window records
``TruncatedHistory`` and stops. Folder, search, and annotation pages that repeat
records already returned record ``invalid_response`` or ``TruncatedAnnotations``
and keep the rows already staged. List rows are recorded before per-dashboard
body reads and per-rule history, so a request-budget stop still leaves the lists.
"""
from datetime import datetime, timedelta, timezone
from math import ceil
from urllib.parse import quote

from apps.commondata.collector.errors import BudgetExhausted, NotConfigured, PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record
from apps.commondata.collector.window import cutoff

from .common import base_url, setting

RULER_PATH = "/api/ruler/grafana/api/v1/rules"
PROVISIONING_PATH = "/api/v1/provisioning/alert-rules"
STATES_PATH = "/api/prometheus/grafana/api/v1/rules"
HISTORY_PATH = "/api/v1/rules/history"
FOLDERS_PATH = "/api/folders"
SILENCES_PATH = "/api/alertmanager/grafana/api/v2/silences"
ALERTS_PATH = "/api/alertmanager/grafana/api/v2/alerts"
ANNOTATIONS_PATH = "/api/annotations"
SEARCH_PATH = "/api/search"
DASHBOARD_PATH = "/api/dashboards/uid/"
FOLDER_PAGE = 1000
SEARCH_PAGE = 1000
HISTORY_LIMIT = 100
ANNOTATION_LIMIT = 100

FOLDERS_DATASET = "grafana_folders"
RULES_DATASET = "grafana_rules"
STATES_DATASET = "grafana_states"
HISTORY_DATASET = "grafana_history"
SILENCES_DATASET = "grafana_silences"
ALERTS_DATASET = "grafana_alerts"
ANNOTATIONS_DATASET = "grafana_annotations"
DASHBOARDS_DATASET = "grafana_dashboards"
DASHBOARD_DATASET = "grafana_dashboard"

DATASETS = frozenset({
    FOLDERS_DATASET, RULES_DATASET, STATES_DATASET, HISTORY_DATASET,
    SILENCES_DATASET, ALERTS_DATASET, ANNOTATIONS_DATASET,
    DASHBOARDS_DATASET, DASHBOARD_DATASET,
})
_AIRPORT_LABELS = ("airport", "airport_name", "site")
GRAFANA = ("GRAFANA_READ_TOKEN", "GRAFANA_URL")


def expected_datasets(settings, credentials):
    if _ready(credentials, settings, *GRAFANA):
        return [
            FOLDERS_DATASET, SILENCES_DATASET, ALERTS_DATASET, ANNOTATIONS_DATASET,
            DASHBOARDS_DATASET, DASHBOARD_DATASET, RULES_DATASET, STATES_DATASET, HISTORY_DATASET,
        ]
    return []


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, target_scope=None):
    del timeout, state_cursor, sleep, prober, target_scope
    if not _ready(credentials, settings, *GRAFANA):
        raise NotConfigured()
    records, error = _grafana(http, credentials, settings, now)
    return Outcome(records, failed=bool(error), error_class=error)


def _ready(credentials, settings, credential, *names):
    if not str((credentials or {}).get(credential) or "").strip():
        return False
    return all(setting(settings, name) for name in names)


def airport_name(folder_title, rule_name, labels):
    """Folder title, unless a label names the airport. The rule name is the last resort."""
    if isinstance(labels, dict):
        for key in _AIRPORT_LABELS:
            value = labels.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if isinstance(folder_title, str) and folder_title.strip():
        return folder_title.strip()
    if isinstance(rule_name, str) and rule_name.strip():
        return rule_name.strip()
    return ""


def _folder_title(titles, folder_ref):
    """Folder title for a UID, or the title itself when that is what Grafana sent.

    The folder map is keyed by UID. Alertmanager's reserved ``grafana_folder``
    label is the folder title, not the UID.
    """
    if not isinstance(folder_ref, str) or not folder_ref:
        return ""
    title = titles.get(folder_ref, "")
    if isinstance(title, str) and title:
        return title
    if folder_ref in titles.values():
        return folder_ref
    return ""


def _grafana(http, credentials, settings, now):
    root = base_url(setting(settings, "GRAFANA_URL")).rstrip("/")
    headers = {
        "Authorization": f"Bearer {credentials['GRAFANA_READ_TOKEN']}",
        "Accept": "application/json",
        "User-Agent": "agora-collector/1",
    }
    records = []
    error = None
    titles = {}

    try:
        folder_records, folder_error, titles = _folders(http, root, headers)
        records.extend(folder_records)
        error = folder_error or error

        silence_records, silence_error = _silences(http, root, headers, titles)
        records.extend(silence_records)
        error = silence_error or error

        alert_records, alert_error = _alerts(http, root, headers, titles)
        records.extend(alert_records)
        error = alert_error or error

        dashboards, dashboard_error, folder_by_dashboard = _dashboards(http, root, headers, titles)
        records.extend(dashboards)
        error = dashboard_error or error

        annotation_records, annotation_error = _annotations(http, root, headers, now, titles, folder_by_dashboard)
        records.extend(annotation_records)
        error = annotation_error or error

        rules, source, rules_error, airports = _rules(http, root, headers, titles)
        if rules_error and rules is None:
            records.append(Record(RULES_DATASET, "poll", state="failed", error_class=rules_error))
            error = rules_error or error
        elif rules is None:
            records.append(Record(RULES_DATASET, source or "ruler", state="failed", error_class="invalid_response"))
            error = error or "invalid_response"
        else:
            records.append(Record(RULES_DATASET, source, rules, snapshot=True))
        error = rules_error or error

        state_records, state_error, state_airports = _states(http, root, headers, titles)
        records.extend(state_records)
        error = state_error or error
        for uid, name in state_airports.items():
            if name and not airports.get(uid):
                airports[uid] = name

        if rules is None:
            records.append(Record(HISTORY_DATASET, "poll", state="failed", error_class=rules_error or "invalid_response"))
        else:
            history_records, history_error = _history(http, root, headers, now, rules, source, airports)
            records.extend(history_records)
            error = history_error or error

        body_records, body_error = _dashboard_bodies(http, root, headers, dashboards, titles)
        records.extend(body_records)
        error = body_error or error
    except BudgetExhausted:
        if error is None:
            raise
    return records, error


def _folders(http, root, headers):
    records = []
    seen = set()
    titles = {}
    page = 1
    while True:
        body, exc = _read(http, root, headers, FOLDERS_PATH, {"limit": FOLDER_PAGE, "page": page})
        if exc:
            records.append(Record(FOLDERS_DATASET, "folders" if not records else f"page-{page}", state="failed", error_class=exc.error_class))
            return records, exc.error_class, titles
        if not isinstance(body, list):
            records.append(Record(FOLDERS_DATASET, f"page-{page}", state="failed", error_class="invalid_response"))
            return records, "invalid_response", titles
        uids = [item.get("uid") for item in body if isinstance(item, dict)]
        fresh = [uid for uid in uids if isinstance(uid, str) and uid and uid not in seen]
        if body and uids and not fresh:
            records.append(Record(FOLDERS_DATASET, f"page-{page}", state="failed", error_class="invalid_response"))
            return records, "invalid_response", titles
        for item in body:
            if not isinstance(item, dict):
                continue
            uid = item.get("uid")
            if not isinstance(uid, str) or not uid or uid in seen:
                continue
            seen.add(uid)
            title = item.get("title") if isinstance(item.get("title"), str) else ""
            titles[uid] = title
            records.append(Record(
                FOLDERS_DATASET, uid,
                {**item, "airport": airport_name(title, "", _labels(item))},
                snapshot=True,
            ))
        if len(body) < FOLDER_PAGE:
            if not records:
                records.append(Record(FOLDERS_DATASET, "folders", {"empty": True, "airport": ""}, snapshot=True))
            return records, None, titles
        page += 1


def _silences(http, root, headers, titles):
    body, exc = _read(http, root, headers, SILENCES_PATH, None)
    if exc:
        return [Record(SILENCES_DATASET, "silences", state="failed", error_class=exc.error_class)], exc.error_class
    if not isinstance(body, list):
        return [Record(SILENCES_DATASET, "silences", state="failed", error_class="invalid_response")], "invalid_response"
    records = []
    error = None
    seen = set()
    for item in body:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            error = "invalid_response"
            continue
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        records.append(Record(SILENCES_DATASET, item["id"], _silence_payload(item, titles), snapshot=True))
    if error and not records:
        return [Record(SILENCES_DATASET, "silences", state="failed", error_class=error)], error
    if error:
        records.append(Record(SILENCES_DATASET, "invalid", state="failed", error_class=error))
    if not records:
        records.append(Record(SILENCES_DATASET, "silences", {"empty": True, "airport": ""}, snapshot=True))
    return records, error


def _silence_payload(item, titles):
    matchers = item.get("matchers") if isinstance(item.get("matchers"), list) else []
    labels = {}
    folder_ref = ""
    parts = []
    for matcher in matchers:
        if not isinstance(matcher, dict):
            continue
        name = matcher.get("name")
        value = matcher.get("value")
        if not isinstance(name, str):
            continue
        text = value if isinstance(value, str) else ""
        parts.append(f"{name}={text}")
        if name in _AIRPORT_LABELS and text.strip():
            labels[name] = text
        if name in {"grafana_folder", "folder"} and text.strip() and not matcher.get("isRegex"):
            folder_ref = text.strip()
    title = _folder_title(titles, folder_ref)
    return {
        "id": item.get("id"),
        "status": _status_text(item.get("status")),
        "matchers": ", ".join(parts),
        "matcher_list": matchers,
        "comment": item.get("comment") if isinstance(item.get("comment"), str) else "",
        "created_by": item.get("createdBy") if isinstance(item.get("createdBy"), str) else "",
        "starts_at": item.get("startsAt") if isinstance(item.get("startsAt"), str) else "",
        "ends_at": item.get("endsAt") if isinstance(item.get("endsAt"), str) else "",
        "updated_at": item.get("updatedAt") if isinstance(item.get("updatedAt"), str) else "",
        "airport": airport_name(title, "", labels),
    }


def _alerts(http, root, headers, titles):
    body, exc = _read(http, root, headers, ALERTS_PATH, None)
    if exc:
        return [Record(ALERTS_DATASET, "alerts", state="failed", error_class=exc.error_class)], exc.error_class
    if not isinstance(body, list):
        return [Record(ALERTS_DATASET, "alerts", state="failed", error_class="invalid_response")], "invalid_response"
    records = []
    error = None
    seen = set()
    for item in body:
        if not isinstance(item, dict):
            error = "invalid_response"
            continue
        fingerprint = item.get("fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            error = "invalid_response"
            continue
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        labels = _labels(item)
        folder_ref = labels.get("grafana_folder") if isinstance(labels.get("grafana_folder"), str) else ""
        records.append(Record(ALERTS_DATASET, fingerprint, {
            "fingerprint": fingerprint,
            "status": _status_text(item.get("status")),
            "starts_at": item.get("startsAt") if isinstance(item.get("startsAt"), str) else "",
            "ends_at": item.get("endsAt") if isinstance(item.get("endsAt"), str) else "",
            "airport": airport_name(_folder_title(titles, folder_ref.strip()), "", labels),
            "labels": labels,
        }, snapshot=True))
    if error and not records:
        return [Record(ALERTS_DATASET, "alerts", state="failed", error_class=error)], error
    if error:
        records.append(Record(ALERTS_DATASET, "invalid", state="failed", error_class=error))
    if not records:
        records.append(Record(ALERTS_DATASET, "alerts", {"empty": True, "airport": ""}, snapshot=True))
    return records, error


def _dashboards(http, root, headers, titles):
    records = []
    seen = set()
    folder_by_dashboard = {}
    page = 1
    while True:
        body, exc = _read(http, root, headers, SEARCH_PATH, {"type": "dash-db", "limit": SEARCH_PAGE, "page": page})
        if exc:
            records.append(Record(DASHBOARDS_DATASET, "search" if not records else f"page-{page}", state="failed", error_class=exc.error_class))
            return records, exc.error_class, folder_by_dashboard
        if not isinstance(body, list):
            records.append(Record(DASHBOARDS_DATASET, f"page-{page}", state="failed", error_class="invalid_response"))
            return records, "invalid_response", folder_by_dashboard
        uids = [item.get("uid") for item in body if isinstance(item, dict)]
        fresh = [uid for uid in uids if isinstance(uid, str) and uid and uid not in seen]
        if body and uids and not fresh:
            records.append(Record(DASHBOARDS_DATASET, f"page-{page}", state="failed", error_class="invalid_response"))
            return records, "invalid_response", folder_by_dashboard
        for item in body:
            if not isinstance(item, dict):
                continue
            uid = item.get("uid")
            if not isinstance(uid, str) or not uid or uid in seen:
                continue
            seen.add(uid)
            folder_uid = item.get("folderUid") if isinstance(item.get("folderUid"), str) else ""
            folder_title = item.get("folderTitle") if isinstance(item.get("folderTitle"), str) else titles.get(folder_uid, "")
            folder_by_dashboard[uid] = folder_title
            tags = item.get("tags") if isinstance(item.get("tags"), list) else []
            records.append(Record(DASHBOARDS_DATASET, uid, {
                "uid": uid,
                "title": item.get("title") if isinstance(item.get("title"), str) else "",
                "folder_uid": folder_uid,
                "folder_title": folder_title,
                "url": item.get("url") if isinstance(item.get("url"), str) else "",
                "tags": ", ".join(tag for tag in tags if isinstance(tag, str)),
                "airport": airport_name(folder_title, "", None),
            }, snapshot=True))
        if len(body) < SEARCH_PAGE:
            if not records:
                records.append(Record(DASHBOARDS_DATASET, "search", {"empty": True, "airport": ""}, snapshot=True))
            return records, None, folder_by_dashboard
        page += 1


def _annotations(http, root, headers, now, titles, folder_by_dashboard):
    records = []
    seen = set()
    window_from = ceil(cutoff(now).timestamp() * 1000)
    window_to = int(now.timestamp() * 1000)
    page = 0
    error = None
    while window_to >= window_from:
        body, exc = _read(http, root, headers, ANNOTATIONS_PATH, {
            "from": window_from, "to": window_to, "limit": ANNOTATION_LIMIT,
        })
        if exc:
            records.append(Record(ANNOTATIONS_DATASET, f"page-{page}", state="failed", error_class=exc.error_class))
            return records, exc.error_class
        if not isinstance(body, list):
            records.append(Record(ANNOTATIONS_DATASET, f"page-{page}", state="failed", error_class="invalid_response"))
            return records, "invalid_response"
        added = 0
        times = []
        for item in body:
            if not isinstance(item, dict):
                error = "invalid_response"
                continue
            identifier = item.get("id")
            if type(identifier) not in (int, str) or identifier in ("", None) or isinstance(identifier, bool):
                error = "invalid_response"
                continue
            if identifier in seen:
                continue
            seen.add(identifier)
            added += 1
            when = item.get("time")
            if type(when) in (int, float) and not isinstance(when, bool):
                times.append(int(when))
            dashboard_uid = item.get("dashboardUID") if isinstance(item.get("dashboardUID"), str) else ""
            tags = item.get("tags") if isinstance(item.get("tags"), list) else []
            folder_title = folder_by_dashboard.get(dashboard_uid, "")
            records.append(Record(ANNOTATIONS_DATASET, str(identifier), {
                "id": identifier,
                "text": item.get("text") if isinstance(item.get("text"), str) else "",
                "dashboard_uid": dashboard_uid,
                "time": int(when) if type(when) in (int, float) and not isinstance(when, bool) else None,
                "tags": ", ".join(tag for tag in tags if isinstance(tag, str)),
                "airport": airport_name(folder_title or titles.get(dashboard_uid, ""), "", None),
            }, snapshot=True))
        if len(body) < ANNOTATION_LIMIT:
            break
        if not times or min(times) >= window_to or added == 0:
            error = "TruncatedAnnotations"
            records.append(Record(ANNOTATIONS_DATASET, f"page-{page}:truncated", state="failed", error_class="TruncatedAnnotations"))
            break
        window_to = min(times) - 1
        page += 1
    if not any(record.state == "settled" for record in records):
        records.append(Record(ANNOTATIONS_DATASET, "annotations", {"empty": True, "airport": ""}, snapshot=True))
    return records, error


def _rules(http, root, headers, titles):
    response = http.request("GET", root + RULER_PATH, headers=headers)
    if response.status_code in (403, 404):
        body, exc = _read(http, root, headers, PROVISIONING_PATH, None)
        if exc:
            return None, "provisioning", exc.error_class, {}
        if not isinstance(body, list):
            return None, "provisioning", "invalid_response", {}
        airports = {}
        for item in body:
            if isinstance(item, dict):
                _stamp_provisioned(item, titles, airports)
        return body, "provisioning", None, airports
    if response.status_code != 200:
        try:
            raise status_error(response)
        except PollError as exc:
            propagate_throttle(exc)
            return None, "ruler", exc.error_class, {}
    try:
        body = response.json()
    except ValueError:
        return None, "ruler", "invalid_response", {}
    if not isinstance(body, dict):
        return None, "ruler", "invalid_response", {}
    airports = {}
    for folder_key, groups in body.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for rule in group.get("rules") or []:
                if isinstance(rule, dict):
                    _stamp_ruler(rule, folder_key, titles, airports)
    return body, "ruler", None, airports


def _states(http, root, headers, titles):
    body, exc = _read(http, root, headers, STATES_PATH, None)
    if exc:
        return [Record(STATES_DATASET, "prometheus", state="failed", error_class=exc.error_class)], exc.error_class, {}
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict) or not isinstance(body["data"].get("groups"), list):
        return [Record(STATES_DATASET, "prometheus", state="failed", error_class="invalid_response")], "invalid_response", {}
    airports = {}
    for group in body["data"]["groups"]:
        if not isinstance(group, dict):
            continue
        folder_title = _group_title(group, titles)
        for rule in group.get("rules") or []:
            if not isinstance(rule, dict):
                continue
            explicit = rule.get("folderUid") if isinstance(rule.get("folderUid"), str) else ""
            title = titles.get(explicit, "") or folder_title
            name = rule.get("name") if isinstance(rule.get("name"), str) else ""
            rule["airport"] = airport_name(title, name, _labels(rule))
            uid = rule.get("uid")
            if isinstance(uid, str) and uid:
                airports[uid] = rule["airport"]
    return [Record(STATES_DATASET, "prometheus", body, snapshot=True)], None, airports


def _history(http, root, headers, now, rules, source, airports):
    records = []
    error = None
    uids = _rule_uids(rules, source)
    if not uids:
        return [Record(HISTORY_DATASET, "history", {"empty": True, "airport": ""})], None
    floor = cutoff(now)
    for uid in uids:
        window_end = now
        page = 0
        airport = airports.get(uid, "")
        while True:
            body, exc = _read(http, root, headers, HISTORY_PATH, {
                "ruleUID": uid, "from": int(floor.timestamp()), "to": int(window_end.timestamp()), "limit": HISTORY_LIMIT,
            })
            if exc:
                records.append(Record(HISTORY_DATASET, f"{uid}:{page}", state="failed", error_class=exc.error_class))
                error = exc.error_class
                break
            stamps = _history_stamps(body)
            if stamps is None:
                error = "TruncatedHistory"
                records.append(Record(HISTORY_DATASET, f"{uid}:truncated", state="failed", error_class="TruncatedHistory"))
                break
            values = body["data"]["values"]
            if values:
                if any(not isinstance(column, list) or len(column) != len(stamps) for column in values):
                    error = "TruncatedHistory"
                    records.append(Record(HISTORY_DATASET, f"{uid}:truncated", state="failed", error_class=error))
                    break
                keep = [i for i, stamp in enumerate(stamps) if stamp >= floor.timestamp() * 1000]
                values = [[column[i] for i in keep] for column in values]
            payload = {**body, "data": {**body["data"], "values": values}, "airport": airport}
            records.append(Record(HISTORY_DATASET, f"{uid}:{page}", payload))
            if len(stamps) < HISTORY_LIMIT or min(stamps) <= floor.timestamp() * 1000:
                break
            oldest = min(stamps)
            step = datetime.fromtimestamp(oldest / 1000, tz=timezone.utc).replace(microsecond=0) + timedelta(seconds=1)
            if int(step.timestamp()) >= int(window_end.timestamp()):
                error = "TruncatedHistory"
                records.append(Record(HISTORY_DATASET, f"{uid}:truncated", state="failed", error_class="TruncatedHistory"))
                break
            window_end = step
            page += 1
    return records, error


def _dashboard_bodies(http, root, headers, dashboards, titles):
    uids = [
        record.source_record for record in dashboards
        if record.state == "settled" and record.payload and record.payload.get("uid")
    ]
    if not uids:
        return [Record(DASHBOARD_DATASET, "dashboards", {"empty": True, "airport": ""}, snapshot=True)], None
    records = []
    error = None
    for uid in uids:
        body, exc = _read(http, root, headers, DASHBOARD_PATH + quote(uid, safe=""), None)
        if exc:
            records.append(Record(DASHBOARD_DATASET, uid, state="failed", error_class=exc.error_class))
            error = exc.error_class
            continue
        if not isinstance(body, dict):
            records.append(Record(DASHBOARD_DATASET, uid, state="failed", error_class="invalid_response"))
            error = "invalid_response"
            continue
        records.append(Record(DASHBOARD_DATASET, uid, _dashboard_payload(uid, body, titles), snapshot=True))
    return records, error


def _dashboard_payload(uid, body, titles):
    meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
    dashboard = body.get("dashboard") if isinstance(body.get("dashboard"), dict) else {}
    folder_uid = meta.get("folderUid") if isinstance(meta.get("folderUid"), str) else ""
    folder_title = meta.get("folderTitle") if isinstance(meta.get("folderTitle"), str) else titles.get(folder_uid, "")
    version = dashboard.get("version")
    return {
        "uid": dashboard.get("uid") if isinstance(dashboard.get("uid"), str) and dashboard.get("uid") else uid,
        "title": dashboard.get("title") if isinstance(dashboard.get("title"), str) else "",
        "folder_uid": folder_uid,
        "version": version if type(version) is int else None,
        "airport": airport_name(folder_title, "", None),
        "meta": meta,
        "dashboard": dashboard,
    }


def _stamp_ruler(rule, folder_key, titles, airports):
    alert = rule.get("grafana_alert") if isinstance(rule.get("grafana_alert"), dict) else {}
    folder_uid = alert.get("namespace_uid") if isinstance(alert.get("namespace_uid"), str) else ""
    title = titles.get(folder_uid, "")
    if not title and isinstance(folder_key, str) and folder_key in titles.values():
        title = folder_key
    labels = _labels(alert) or _labels(rule)
    name = alert.get("title") if isinstance(alert.get("title"), str) else ""
    if not name and isinstance(rule.get("name"), str):
        name = rule["name"]
    airport = airport_name(title, name, labels)
    if alert:
        alert["airport"] = airport
    rule["airport"] = airport
    uid = alert.get("uid") if isinstance(alert.get("uid"), str) else None
    if uid:
        airports[uid] = airport


def _stamp_provisioned(item, titles, airports):
    folder_uid = item.get("folderUID") if isinstance(item.get("folderUID"), str) else ""
    title = titles.get(folder_uid, "")
    name = item.get("title") if isinstance(item.get("title"), str) else ""
    airport = airport_name(title, name, _labels(item))
    item["airport"] = airport
    uid = item.get("uid")
    if isinstance(uid, str) and uid:
        airports[uid] = airport


def _group_title(group, titles):
    folder_uid = group.get("folderUid")
    if isinstance(folder_uid, str) and folder_uid in titles:
        return titles[folder_uid]
    file = group.get("file") if isinstance(group.get("file"), str) else ""
    if file in titles.values():
        return file
    if "/" in file:
        last = file.rsplit("/", 1)[-1]
        if last in titles.values():
            return last
    return ""


def _rule_uids(body, source):
    uids = []
    seen = set()
    if source == "ruler" and isinstance(body, dict):
        groups = (group for items in body.values() if isinstance(items, list) for group in items if isinstance(group, dict))
        rules = (rule for group in groups for rule in (group.get("rules") or []) if isinstance(rule, dict))
        for rule in rules:
            alert = rule.get("grafana_alert") if isinstance(rule.get("grafana_alert"), dict) else {}
            uid = alert.get("uid")
            if isinstance(uid, str) and uid and uid not in seen:
                seen.add(uid)
                uids.append(uid)
    if source == "provisioning" and isinstance(body, list):
        for rule in body:
            uid = rule.get("uid") if isinstance(rule, dict) else None
            if isinstance(uid, str) and uid and uid not in seen:
                seen.add(uid)
                uids.append(uid)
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


def _labels(item):
    if not isinstance(item, dict):
        return {}
    labels = item.get("labels")
    return labels if isinstance(labels, dict) else {}


def _status_text(value):
    if isinstance(value, dict):
        state = value.get("state")
        return state if isinstance(state, str) else ""
    if isinstance(value, str):
        return value
    return ""


def _read(http, root, headers, path, params):
    try:
        return _json(http, root, headers, path, params), None
    except PollError as exc:
        propagate_throttle(exc)
        return None, exc


def _json(http, root, headers, path, params=None):
    response = http.request("GET", root + path, headers=headers, params=params)
    if response.status_code != 200:
        raise status_error(response)
    return response.json()
