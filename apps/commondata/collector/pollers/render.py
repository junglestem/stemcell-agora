"""Read-only Render poll: paginated services, then each service's latest deploy.

The API key is a bearer token and is not staged. A workspace that exceeds 20 pages fails the poll.
Every service and deploy is bound to the owner the request asked for. A payload ``ownerId`` that
names a different owner is rejected.
"""
import re

from apps.commondata.collector.errors import PollError
from apps.commondata.collector.stage import Outcome, Record

from .common import request_json, require_credentials, require_setting

API = "https://api.render.com/v1"
PAGE_SIZE = 100
MAX_PAGES = 20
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
    seen = set()
    cursor = None
    for _ in range(MAX_PAGES):
        params = {"ownerId": owner, "includePreviews": "false", "limit": PAGE_SIZE}
        if cursor:
            params["cursor"] = cursor
        page = request_json(http, "GET", f"{API}/services", headers=headers, params=params)
        if not isinstance(page, list):
            raise PollError("invalid_response")
        for element in page:
            if not isinstance(element, dict) or not isinstance(element.get("service"), dict) or not element.get("cursor"):
                raise PollError("invalid_response")
            if element["cursor"] in seen:
                raise PollError("invalid_response")
            seen.add(element["cursor"])
            service = element["service"]
            service_id = service.get("id")
            if not isinstance(service_id, str) or not service_id:
                raise PollError("invalid_response")
            records.append(_owned(SERVICE_DATASET, service_id, service, owner))
        if len(page) < PAGE_SIZE:
            break
        cursor = page[-1]["cursor"]
    else:
        raise PollError("too_many")
    for record in list(records):
        deploys = request_json(http, "GET", f"{API}/services/{record.source_record}/deploys", headers=headers, params={"limit": 1})
        if not isinstance(deploys, list):
            raise PollError("invalid_response")
        if not deploys:
            continue
        deploy = deploys[0].get("deploy") if isinstance(deploys[0], dict) else None
        if not isinstance(deploy, dict):
            raise PollError("invalid_response")
        deploy_id = deploy.get("id") or record.source_record
        records.append(_owned(DEPLOY_DATASET, f"{record.source_record}:{deploy_id}", deploy, owner))
    return Outcome(records, complete_datasets=(SERVICE_DATASET,))


def _owned(dataset, source, payload, owner):
    """Bind the record to the queried owner. A different ``ownerId`` on the object is a conflict."""
    if isinstance(payload, dict):
        found = payload.get("ownerId")
        if found not in (None, "") and str(found) != owner:
            raise PollError("conflicting_scope")
    return Record(dataset, source, payload, scope={"account": owner}, snapshot=dataset == SERVICE_DATASET)
