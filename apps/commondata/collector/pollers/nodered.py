"""Read-only Node-RED poll. One POST exchanges the password for a token; every data request is a GET.

The access token is kept for the persistence guard and is not staged. A flow node is projected to
its structural fields. A ``credentials`` key is staged as ``{"present": true}`` and the secret
itself is dropped, including when it lives in a URL, a header pair, or the node's code. The newest
12 snapshots of each dataset are kept.
"""
from apps.commondata.collector.errors import PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.project import project_flow_node
from apps.commondata.collector.stage import Outcome, Record

from .common import base_url, request_json, require_credentials, setting
from .hosts import NODERED_URL as DEFAULT_URL

TOKEN_PATH = "/auth/token"
FLOWS_PATH, SETTINGS_PATH, FLOWS_STATE_PATH, DIAGNOSTICS_PATH = "/flows", "/settings", "/flows/state", "/diagnostics"
OPTIONAL_PATHS = (FLOWS_STATE_PATH, DIAGNOSTICS_PATH)
KEEP_FACTS = 12
SETTINGS_DATASET = "settings"
FLOWS_REVISION_DATASET = "flows_revision"
FLOW_NODE_DATASET = "flow_node"
FLOWS_STATE_DATASET = "flows_state"
DIAGNOSTICS_DATASET = "diagnostics"

DATASETS = (
    SETTINGS_DATASET,
    FLOWS_REVISION_DATASET,
    FLOW_NODE_DATASET,
    FLOWS_STATE_DATASET,
    DIAGNOSTICS_DATASET,
)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "NODERED_USERNAME", "NODERED_PASSWORD")
    root = base_url(setting(settings, "NODERED_URL", DEFAULT_URL), https_only=True)
    token = _token(http, root, credentials["NODERED_USERNAME"], credentials["NODERED_PASSWORD"])
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    runtime = _get(http, root, SETTINGS_PATH, headers)
    flows = _get(http, root, FLOWS_PATH, {**headers, "Node-RED-API-Version": "v2"})
    state = _get(http, root, FLOWS_STATE_PATH, headers, optional=True)
    diagnostics = _get(http, root, DIAGNOSTICS_PATH, headers, optional=True)
    if not isinstance(runtime, dict) or not isinstance(flows, (dict, list)):
        raise PollError("invalid_response")
    nodes = flows.get("flows") if isinstance(flows, dict) else flows
    if not isinstance(nodes, list) or not all(isinstance(node, dict) for node in nodes):
        raise PollError("invalid_response")
    records = [Record(SETTINGS_DATASET, "settings", runtime, keep=KEEP_FACTS, snapshot=True)]
    if isinstance(flows, dict) and flows.get("rev"):
        records.append(Record(FLOWS_REVISION_DATASET, "rev", {"rev": flows.get("rev")}, keep=KEEP_FACTS, snapshot=True))
    for index, node in enumerate(nodes):
        records.append(Record(FLOW_NODE_DATASET, str(node.get("id") or index), project_flow_node(node), keep=KEEP_FACTS, snapshot=True))
    if state is not None:
        records.append(Record(FLOWS_STATE_DATASET, "state", state, keep=KEEP_FACTS, snapshot=True))
    if diagnostics is not None:
        records.append(Record(DIAGNOSTICS_DATASET, "diagnostics", diagnostics, keep=KEEP_FACTS, snapshot=True))
    return Outcome(records, secrets=[token])


def _token(http, root, username, password):
    body = request_json(http, "POST", root + TOKEN_PATH, json={
        "client_id": "node-red-admin", "grant_type": "password", "scope": "read", "username": username, "password": password,
    }, headers={"Accept": "application/json"})
    token = body.get("access_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise PollError("invalid_response")
    return token


def _get(http, root, path, headers, optional=False):
    if path not in (FLOWS_PATH, SETTINGS_PATH, FLOWS_STATE_PATH, DIAGNOSTICS_PATH):
        raise PollError("refused_path")
    response = http.request("GET", root + path, headers=headers)
    if response.status_code == 404 and optional and path in OPTIONAL_PATHS:
        return None
    if response.status_code != 200:
        raise status_error(response)
    body = response.json()
    if path == FLOWS_PATH and not isinstance(body, (dict, list)):
        raise PollError("invalid_response")
    if path != FLOWS_PATH and not isinstance(body, dict):
        raise PollError("invalid_response")
    return body
