"""Grafana provisioning rendered from the twin registry.

The datasource logs in as grafana_ro. Queries name telemetry_measurement only.
The operational, financial and people schemas are not referenced.
"""
from __future__ import annotations

import json


DATASOURCE_UID = "canopy-ts"


def _quote(value) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _database(name: str) -> str:
    cleaned = "".join(ch for ch in (name or "") if ch.isalnum() or ch == "_")
    return cleaned or "agora"


def bundle(*, twins, thresholds, contacts, previous_uids, database) -> dict:
    """`twins` are {id, label}. `thresholds` are {id, twin_id, twin_label, metric, lower, upper}.

    `contacts` are {threshold_id, address}. `previous_uids` maps twin id to the uid last emitted.
    """
    database = _database(database)
    files = {
        "provisioning/datasources/canopy.yaml": _datasource(database),
        "provisioning/dashboards/canopy.yaml": _dashboard_provider(),
    }
    live = {}
    for twin in twins:
        uid = f"twin-{int(twin['id'])}"
        live[int(twin["id"])] = uid
        files[f"dashboards/{uid}.json"] = json.dumps(_dashboard(twin, uid), indent=2)
    files["provisioning/alerting/canopy.yaml"] = _alerts(thresholds, contacts)
    removed = [uid for twin_id, uid in previous_uids.items() if int(twin_id) not in live]
    files["dashboards/tombstones.json"] = json.dumps(
        [{"uid": uid, "delete": True} for uid in sorted(removed)], indent=2
    )
    return {"files": files, "live": live, "removed": removed}


def _datasource(database: str) -> str:
    return "\n".join([
        "apiVersion: 1",
        "datasources:",
        "  - name: Canopy",
        f"    uid: {DATASOURCE_UID}",
        "    type: grafana-postgresql-datasource",
        "    access: proxy",
        "    user: grafana_ro",
        "    editable: false",
        "    jsonData:",
        f"      database: {database}",
        "      sslmode: require",
        "      timescaledb: true",
        "      postgresVersion: 1600",
        "    secureJsonData:",
        "      password: $__env{GRAFANA_RO_PASSWORD}",
        "",
    ])


def _dashboard_provider() -> str:
    return "\n".join([
        "apiVersion: 1",
        "providers:",
        "  - name: canopy-generated",
        "    orgId: 1",
        "    folder: Canopy",
        "    type: file",
        "    disableDeletion: false",
        "    allowUiUpdates: false",
        "    updateIntervalSeconds: 30",
        "    options:",
        "      path: /etc/grafana/provisioning/dashboards/canopy",
        "",
    ])


def _dashboard(twin, uid: str) -> dict:
    twin_id = int(twin["id"])
    sql = (
        "SELECT ts AS time, value FROM telemetry_measurement "
        f"WHERE twin_id = {twin_id} AND ts > now() - interval '6 hours'"
    )
    return {
        "uid": uid,
        "title": twin["label"],
        "tags": ["canopy"],
        "timezone": "utc",
        "schemaVersion": 39,
        "panels": [{
            "type": "timeseries",
            "title": twin["label"],
            "datasource": {"type": "grafana-postgresql-datasource", "uid": DATASOURCE_UID},
            "targets": [{"refId": "A", "format": "time_series", "rawSql": sql}],
        }],
    }


def _alerts(thresholds, contacts) -> str:
    by_threshold = {}
    for contact in contacts:
        by_threshold.setdefault(int(contact["threshold_id"]), []).append(contact["address"])
    lines = ["apiVersion: 1", "contactPoints:"]
    groups = ["groups:"]
    for row in thresholds:
        addresses = [address for address in by_threshold.get(int(row["id"]), []) if "@" in address]
        if not addresses:
            continue
        name = f"canopy-twin-{int(row['twin_id'])}-{int(row['id'])}"
        lines.append("  - orgId: 1")
        lines.append(f"    name: {name}")
        lines.append("    receivers:")
        lines.append(f"      - uid: cp-{int(row['id'])}")
        lines.append("        type: email")
        lines.append("        settings:")
        lines.append(f"          addresses: {_quote('; '.join(addresses))}")
        rule = _rule(row)
        if rule is None:
            continue
        groups.append("  - orgId: 1")
        groups.append(f"    name: {name}")
        groups.append("    folder: Canopy")
        groups.append("    interval: 1m")
        groups.append("    rules:")
        groups.extend(rule)
    if len(lines) == 2:
        lines.append("  []")
    return "\n".join(lines + [""] + groups + [""])


def _rule(row) -> list[str] | None:
    twin_id = int(row["twin_id"])
    metric = str(row["metric"]).replace("'", "")
    sql = (
        "SELECT ts AS time, value FROM telemetry_measurement "
        f"WHERE twin_id = {twin_id} AND metric = '{metric}' "
        "AND ts > now() - interval '10 minutes'"
    )
    rules = []
    if row.get("lower") is not None:
        rules.append(_one_rule(row, "low", "lt", row["lower"], sql))
    if row.get("upper") is not None:
        rules.append(_one_rule(row, "high", "gt", row["upper"], sql))
    return rules or None


def _one_rule(row, suffix, evaluator, bound, sql) -> str:
    title = f"{row['twin_label']} {row['metric']} {suffix}"
    return "\n".join([
        f"      - uid: rule-{int(row['id'])}-{suffix}",
        f"        title: {_quote(title)}",
        "        condition: C",
        "        noDataState: NoData",
        "        execErrState: Error",
        "        data:",
        "          - refId: A",
        f"            datasourceUid: {DATASOURCE_UID}",
        f"            model: {{refId: A, format: time_series, rawSql: {_quote(sql)}}}",
        "          - refId: B",
        "            datasourceUid: __expr__",
        "            model: {refId: B, type: reduce, expression: A, reducer: last}",
        "          - refId: C",
        "            datasourceUid: __expr__",
        f"            model: {{refId: C, type: threshold, expression: B, conditions: [{{evaluator: {{type: {evaluator}, params: [{bound}]}}}}]}}",
    ])
