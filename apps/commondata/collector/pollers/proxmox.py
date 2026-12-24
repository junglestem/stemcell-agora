"""Read-only Proxmox poll. GET only, of the same paths the Moab adapter asks for.

Cluster entries and guest templates are staged with everything else the API returns. Backup tasks
are still requested as vzdump tasks from the last seven days, limited to 100 per node.
"""
from apps.commondata.collector.errors import PollError
from apps.commondata.collector.stage import Outcome, Record

from .common import base_url, request_json, require_credentials, require_setting, segment, tls_verify

ENDPOINTS = (
    "/cluster/status",
    "/nodes/{node}/status",
    "/nodes/{node}/qemu",
    "/nodes/{node}/lxc",
    "/nodes/{node}/storage",
    "/nodes/{node}/tasks",
)
BACKUP_WINDOW_SECONDS = 7 * 24 * 3600
BACKUP_LIMIT = 100
_NODE = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
CLUSTER_STATUS_DATASET = "cluster_status"
NODE_STATUS_DATASET = "node_status"
QEMU_DATASET = "qemu"
LXC_DATASET = "lxc"
STORAGE_DATASET = "storage"
TASKS_DATASET = "tasks"

DATASETS = (
    CLUSTER_STATUS_DATASET,
    NODE_STATUS_DATASET,
    QEMU_DATASET,
    LXC_DATASET,
    STORAGE_DATASET,
    TASKS_DATASET,
)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET")
    host = base_url(require_setting(settings, "PROXMOX_HOST"))
    verify = tls_verify(settings, "PROXMOX_CA_FILE", "PROXMOX_VERIFY_TLS")
    headers = {
        "Authorization": f"PVEAPIToken={credentials['PROXMOX_TOKEN_ID']}={credentials['PROXMOX_TOKEN_SECRET']}",
        "Accept": "application/json",
    }
    root = f"{host}/api2/json"

    def get(template, params=None, **parts):
        if template not in ENDPOINTS:
            raise PollError("refused_path")
        path = template.format(**{key: segment(value, _NODE) for key, value in parts.items()})
        body = request_json(http, "GET", root + path, headers=headers, params=params, verify=verify)
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, (list, dict)):
            raise PollError("invalid_response")
        return data

    records = []
    cluster = get("/cluster/status")
    if not isinstance(cluster, list):
        raise PollError("invalid_response")
    online = []
    for index, item in enumerate(cluster):
        if not isinstance(item, dict):
            raise PollError("invalid_response")
        records.append(Record(CLUSTER_STATUS_DATASET, f"{index}:{item.get('name', index)}", item, snapshot=True))
        if item.get("type") == "node" and item.get("online") in (1, True) and isinstance(item.get("name"), str):
            online.append(segment(item["name"], _NODE))
    since = int(now.timestamp()) - BACKUP_WINDOW_SECONDS
    for node in online:
        status = get("/nodes/{node}/status", node=node)
        records.append(Record(NODE_STATUS_DATASET, node, status if isinstance(status, dict) else {"data": status}, snapshot=True))
        for dataset, template in ((QEMU_DATASET, "/nodes/{node}/qemu"), (LXC_DATASET, "/nodes/{node}/lxc"), (STORAGE_DATASET, "/nodes/{node}/storage")):
            rows = get(template, node=node)
            if not isinstance(rows, list):
                raise PollError("invalid_response")
            for index, item in enumerate(rows):
                records.append(Record(dataset, f"{node}:{_item_id(item, index)}", item, snapshot=True))
        tasks = get("/nodes/{node}/tasks", {"typefilter": "vzdump", "since": since, "limit": BACKUP_LIMIT}, node=node)
        if not isinstance(tasks, list):
            raise PollError("invalid_response")
        for index, item in enumerate(tasks):
            records.append(Record(TASKS_DATASET, f"{node}:{_item_id(item, index)}", item, snapshot=True))
    return Outcome(records)


def _item_id(item, index):
    if isinstance(item, dict):
        for key in ("vmid", "storage", "upid", "id"):
            if item.get(key) not in (None, ""):
                return item[key]
    return index
