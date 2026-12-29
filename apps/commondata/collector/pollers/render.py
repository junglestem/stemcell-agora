"""Read-only Render poll: every service the owner can see, then every deploy of each.

The API key is a bearer token and is not staged. Preview services are included.
Service and deploy pages continue until the API returns a short page. There is no
page cap. A full page with no cursor, or a cursor that repeats, fails the poll
instead of stopping early. A request-budget stop is the scheduler's: rows already
built stay, and the unfinished lists are not retired.

Every service and deploy is bound to the owner the request asked for. A payload
``ownerId`` that names a different owner is rejected.
"""
import re
from urllib.parse import quote

from apps.commondata.collector.errors import PollError
from apps.commondata.collector.stage import Outcome, Record

from .common import request_json, require_credentials, require_setting

API = "https://api.render.com/v1"
PAGE_SIZE = 100
OWNER = re.compile(r"[a-z]{2,8}-[a-z0-9]{4,64}")
SERVICE_DATASET = "service"
DEPLOY_DATASET = "deploy"

DATASETS = (SERVICE_DATASET, DEPLOY_DATASET)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "RENDER_API_KEY")
    owner = require_setting(settings, "RENDER_OWNER_ID")
    if not OWNER.fullmatch(owner):
        raise PollError("invalid_settings")
    headers = {"Authorization": f"Bearer {credentials['RENDER_API_KEY']}", "Accept": "application/json"}
    records = []
    services = _pages(http, headers, f"{API}/services", {
        "ownerId": owner, "includePreviews": "true", "limit": PAGE_SIZE,
    }, "service", require_cursor=True)
    for element in services:
        service = element["service"]
        service_id = service.get("id")
        if not isinstance(service_id, str) or not service_id:
            raise PollError("invalid_response")
        records.append(_owned(SERVICE_DATASET, service_id, service, owner))
    for record in list(records):
        deploys = _pages(
            http, headers,
            f"{API}/services/{quote(record.source_record, safe='')}/deploys",
            {"limit": PAGE_SIZE}, "deploy", require_cursor=False,
        )
        seen = set()
        for element in deploys:
            deploy = element["deploy"]
            deploy_id = deploy.get("id") or record.source_record
            source = f"{record.source_record}:{deploy_id}"
            if source in seen:
                raise PollError("invalid_response")
            seen.add(source)
            records.append(_owned(DEPLOY_DATASET, source, deploy, owner))
    return Outcome(records, complete_datasets=DATASETS)


def _pages(http, headers, url, params, key, *, require_cursor):
    """Every wrapped object, following cursors until a short page."""
    found = []
    seen = set()
    cursor = None
    while True:
        query = dict(params)
        if cursor:
            query["cursor"] = cursor
        page = request_json(http, "GET", url, headers=headers, params=query)
        if not isinstance(page, list):
            raise PollError("invalid_response")
        for element in page:
            if not isinstance(element, dict) or not isinstance(element.get(key), dict):
                raise PollError("invalid_response")
            marker = element.get("cursor")
            if marker in (None, ""):
                if require_cursor:
                    raise PollError("invalid_response")
            elif not isinstance(marker, str) or marker in seen:
                raise PollError("invalid_response")
            else:
                seen.add(marker)
            found.append(element)
        if len(page) < PAGE_SIZE:
            return found
        cursor = page[-1].get("cursor") if page else None
        if not isinstance(cursor, str) or not cursor:
            raise PollError("invalid_response")


def _owned(dataset, source, payload, owner):
    """Bind the record to the queried owner. A different ``ownerId`` on the object is a conflict."""
    if isinstance(payload, dict):
        found = payload.get("ownerId")
        if found not in (None, "") and str(found) != owner:
            raise PollError("conflicting_scope")
    return Record(dataset, source, payload, scope={"account": owner}, snapshot=True)
