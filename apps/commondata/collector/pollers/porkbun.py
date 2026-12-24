"""Read-only Porkbun poll. Both reads are POSTs; the key pair is in the request body and is never staged.

Every record type in a retrieve response is staged. A domain whose DNS is not local, or whose API
access is disabled, is staged as a domain and its zone is not requested.
"""
import re
from urllib.parse import quote

from apps.commondata.collector.errors import PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials

HOST = "https://api.porkbun.com/api/json/v3"
PAGE_SIZE = 1000
PACE_SECONDS = 0.5
ACCESS_DISABLED = "API_ACCESS_DISABLED"
ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
REJECTED = ("INVALID_API", "API_KEY_", "INVALID_USER")
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
DATASETS = frozenset({"domain", "dns_access", "dns_record"})

DOMAIN_DATASET = "domain"
DNS_ACCESS_DATASET = "dns_access"
DNS_RECORD_DATASET = "dns_record"

# dns_access is a diagnostic emitted only when a DNS read is refused.
DIAGNOSTIC_DATASETS = frozenset({DNS_ACCESS_DATASET})


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "PORKBUN_API_KEY", "PORKBUN_SECRET_API_KEY")
    auth = {"apikey": credentials["PORKBUN_API_KEY"], "secretapikey": credentials["PORKBUN_SECRET_API_KEY"]}
    pause = sleep or _pause
    domains, external = _domains(http, auth)
    records = []
    for item in domains:
        payload = {key: value for key, value in item.items() if key not in auth}
        records.append(Record(DOMAIN_DATASET, item["domain"].lower(), payload, snapshot=True))
    for item in domains:
        name = item["domain"].lower()
        if name in external:
            continue
        pause(PACE_SECONDS)
        zone = _post(http, f"/dns/retrieve/{quote(name, safe='')}", auth, tolerate=ACCESS_DISABLED)
        if zone is None:
            records.append(Record(DNS_ACCESS_DATASET, name, {"domain": name, "api_access": False}, snapshot=True))
            continue
        zone_records = zone.get("records")
        if not isinstance(zone_records, list):
            raise PollError("invalid_response")
        for index, record in enumerate(zone_records):
            if not isinstance(record, dict):
                raise PollError("invalid_response")
            records.append(Record(DNS_RECORD_DATASET, f"{name}:{record.get('type')}:{record.get('name')}:{index}", record, snapshot=True))
    return Outcome(records)


def _domains(http, auth):
    rows, seen, external, start = [], set(), set(), 0
    while True:
        payload = _post(http, "/domain/listAll", auth, extra={"start": start})
        page = payload.get("domains")
        if not isinstance(page, list) or len(page) > PAGE_SIZE:
            raise PollError("invalid_response")
        for item in page:
            if not isinstance(item, dict) or not isinstance(item.get("domain"), str) or not NAME.fullmatch(item["domain"]):
                raise PollError("invalid_response")
            name = item["domain"].lower()
            if name in seen:
                raise PollError("invalid_response")
            seen.add(name)
            if _flag(item.get("notLocal")):
                external.add(name)
            rows.append(item)
        if len(page) < PAGE_SIZE:
            return rows, external
        start += len(page)


def _post(http, path, auth, *, extra=None, tolerate=None):
    response = http.request("POST", HOST + path, json={**auth, **(extra or {})})
    try:
        payload = response.json()
    except PollError:
        payload = None
    code = payload.get("code") if isinstance(payload, dict) else None
    code = code if isinstance(code, str) and ERROR_CODE.fullmatch(code) else None
    if tolerate and code == tolerate:
        return None
    if code and code.startswith(REJECTED):
        raise status_error(response)
    if response.status_code != 200 or not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        if response.status_code != 200:
            raise status_error(response)
        raise PollError("invalid_response")
    return payload


def _flag(value):
    if value in (1, "1", True):
        return True
    if value in (0, "0", False, None):
        return False
    raise PollError("invalid_response")


def _pause(seconds):
    import time
    time.sleep(seconds)
