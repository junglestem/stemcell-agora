"""Home Assistant's structured REST reads, with full payloads staged through the collector."""
from collections import Counter
from datetime import timedelta, timezone
from urllib.parse import quote

from apps.commondata.collector.capture import payload_hash
from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.redact import redact
from apps.commondata.collector.stage import Outcome, Record, record_batch

from .common import base_url, request_json, require_credentials, require_setting, source_id

STATES_PATH = "/api/states"
CONFIG_PATH = "/api/config"
CONFIG_DATASET = "config"
STATE_DATASET = "state"
HISTORY_DATASET = "history"
LOGBOOK_DATASET = "logbook"
CALENDAR_DATASET = "calendar"
CALENDAR_EVENT_DATASET = "calendar_event"
HISTORY_BATCH_SIZE = 50

STATIC_READS = (
    ("api_status", "/api/", dict),
    ("service", "/api/services", list),
    ("event", "/api/events", list),
    ("component", "/api/components", list),
    ("discovery_info", "/api/discovery_info", dict),
)
# Calendar events use a separate dataset and remain required once the list is available.
OPTIONAL_DATASETS = {"discovery_info", CALENDAR_DATASET}


DATASETS = (
    CONFIG_DATASET, STATE_DATASET, HISTORY_DATASET, LOGBOOK_DATASET, CALENDAR_DATASET,
    CALENDAR_EVENT_DATASET, *(dataset for dataset, _, _ in STATIC_READS),
)


def _objects(payload):
    if not all(isinstance(item, dict) for item in payload):
        raise PollError("invalid_response")
    return payload


def _observations(dataset, items, *, context=None):
    # Overlapping windows re-verify the same records. Count identical entries
    # within a reply so even indistinguishable logbook entries are kept.
    occurrences = Counter()
    for item in items:
        payload = {**context, **item} if context else item
        digest = payload_hash(redact(payload))
        occurrences[digest] += 1
        yield Record(dataset, f"{digest}:{occurrences[digest]}", payload, snapshot=True)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "HOMEASSISTANT_TOKEN")
    root = base_url(require_setting(settings, "HOMEASSISTANT_URL"))
    headers = {"Authorization": f"Bearer {credentials['HOMEASSISTANT_TOKEN']}", "Accept": "application/json"}

    def get(path, expected, **kwargs):
        payload = request_json(http, "GET", root + path, headers=headers, **kwargs)
        if not isinstance(payload, expected):
            raise PollError("invalid_response")
        return payload

    config = get(CONFIG_PATH, dict)
    states = _objects(get(STATES_PATH, list))
    records = record_batch()
    records.append(Record(CONFIG_DATASET, "config", config, snapshot=True))
    complete = {CONFIG_DATASET}
    error = None

    def read_records(dataset, source, read):
        nonlocal error
        try:
            records.extend(read())
        except PollError as exc:
            propagate_throttle(exc)
            if dataset in OPTIONAL_DATASETS and exc.error_class == "HTTP_404":
                return False
            records.append(Record(dataset, source, state="failed", error_class=exc.error_class))
            error = exc.error_class
            return False
        return True

    entity_ids = []
    for index, item in enumerate(states):
        entity_id = item.get("entity_id")
        if isinstance(entity_id, str) and entity_id.strip():
            entity_ids.append(entity_id)
        records.append(Record(STATE_DATASET, source_id(item, index, "entity_id"), item, snapshot=True))
    states_complete = len(entity_ids) == len(states)
    del states
    if states_complete:
        complete.add(STATE_DATASET)

    for dataset, path, expected in STATIC_READS:
        if read_records(dataset, path, lambda: _static_records(dataset, get(path, expected))):
            complete.add(dataset)

    now = now.astimezone(timezone.utc)
    start = quote((now - timedelta(days=1)).isoformat(), safe="")
    end = now.isoformat()
    if read_records(LOGBOOK_DATASET, "logbook", lambda: _observations(
        LOGBOOK_DATASET, _objects(get(f"/api/logbook/{start}", list, params={"end_time": end})),
    )):
        complete.add(LOGBOOK_DATASET)

    history_complete = states_complete
    entity_ids = list(dict.fromkeys(entity_ids))
    for offset in range(0, len(entity_ids), HISTORY_BATCH_SIZE):
        batch = entity_ids[offset:offset + HISTORY_BATCH_SIZE]
        if not read_records(HISTORY_DATASET, f"history:{offset}", lambda: _history(
            get, start, end, batch,
        )):
            history_complete = False
    if history_complete:
        complete.add(HISTORY_DATASET)

    calendar_end = (now + timedelta(days=1)).isoformat()
    if read_records(CALENDAR_DATASET, "calendars", lambda: _calendars(
        get, read_records, complete, end, calendar_end,
    )):
        complete.add(CALENDAR_DATASET)

    return Outcome(records, complete_datasets=complete, partial=not states_complete,
                   failed=error is not None, error_class=error)


def _static_records(dataset, payload):
    if isinstance(payload, dict):
        yield Record(dataset, dataset, payload, snapshot=True)
    else:
        for item in payload:
            if dataset == "component" and isinstance(item, str):
                yield Record(dataset, item, {"name": item}, snapshot=True)
            elif isinstance(item, dict):
                yield Record(dataset, source_id(item, payload_hash(redact(item)), "domain", "event"),
                             item, snapshot=True)
            else:
                raise PollError("invalid_response")


def _calendars(get, read_records, complete, start, end):
    calendars = _objects(get("/api/calendars", list))
    events_complete = True
    for calendar in calendars:
        entity_id = calendar.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id.strip():
            raise PollError("invalid_response")
        yield Record(CALENDAR_DATASET, entity_id, calendar, snapshot=True)
        path = f"/api/calendars/{quote(entity_id, safe='')}"
        if not read_records(CALENDAR_EVENT_DATASET, entity_id, lambda: _observations(
            CALENDAR_EVENT_DATASET,
            _objects(get(path, list, params={"start": start, "end": end})),
            context={"calendar_entity_id": entity_id},
        )):
            events_complete = False
    if events_complete:
        complete.add(CALENDAR_EVENT_DATASET)


def _history(get, start, end, batch):
    series = get(f"/api/history/period/{start}", list, params={
        "filter_entity_id": ",".join(batch), "end_time": end, "significant_changes_only": "0",
    })
    for entity_history in series:
        if not isinstance(entity_history, list):
            raise PollError("invalid_response")
        yield from _observations(HISTORY_DATASET, _objects(entity_history))
