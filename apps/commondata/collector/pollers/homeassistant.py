"""Read-only Home Assistant poll: GET /api/states and GET /api/config.

Every entity the states list returns is staged. Secret-like attribute keys are redacted at staging.
"""
from apps.commondata.collector.errors import PollError
from apps.commondata.collector.stage import Outcome, Record

from .common import base_url, request_json, require_credentials, require_setting, source_id

STATES_PATH = "/api/states"
CONFIG_PATH = "/api/config"
CONFIG_DATASET = "config"
STATE_DATASET = "state"

DATASETS = (CONFIG_DATASET, STATE_DATASET)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "HOMEASSISTANT_TOKEN")
    root = base_url(require_setting(settings, "HOMEASSISTANT_URL"))
    headers = {"Authorization": f"Bearer {credentials['HOMEASSISTANT_TOKEN']}", "Accept": "application/json"}

    def get(path):
        if path not in (STATES_PATH, CONFIG_PATH):
            raise PollError("refused_path")
        return request_json(http, "GET", root + path, headers=headers)

    config = get(CONFIG_PATH)
    states = get(STATES_PATH)
    if not isinstance(config, dict) or not isinstance(states, list):
        raise PollError("invalid_response")
    records = [Record(CONFIG_DATASET, "config", config, snapshot=True)]
    complete = True
    for index, item in enumerate(states):
        if not isinstance(item, dict):
            raise PollError("invalid_response")
        stable = isinstance(item.get("entity_id"), str) and bool(item["entity_id"].strip())
        complete = complete and stable
        records.append(Record(STATE_DATASET, source_id(item, index, "entity_id"), item, snapshot=stable))
    return Outcome(records, complete_datasets=DATASETS if complete else (), partial=not complete)
