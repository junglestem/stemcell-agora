"""Read-only Porkbun poll. Request credentials and TLS private keys are never staged.

Every record type in a retrieve response is staged. A domain whose DNS is not local, or whose API
access is disabled, is staged as a domain and its zone is not requested.
"""
import re
from urllib.parse import quote

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials, unserved_dataset_error

_NO_RESPONSE = object()

HOST = "https://api.porkbun.com/api/json/v3"
PAGE_SIZE = 1000
PACE_SECONDS = 0.5
ACCESS_DISABLED = "API_ACCESS_DISABLED"
ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
REJECTED = ("INVALID_API", "API_KEY_", "INVALID_USER")
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
DOMAIN_READS = (
    ("nameservers", "/domain/getNs"),
    ("url_forwarding", "/domain/getUrlForwarding"),
    ("email_forwarding", "/email/getForwards"),
    ("glue", "/domain/getGlue"),
    ("dnssec", "/dns/getDnssecRecords"),
    ("ssl_bundle", "/ssl/retrieve"),
)
DATASETS = frozenset({
    "domain", "dns_access", "dns_record", "nameservers", "url_forwarding",
    "email_forwarding", "glue", "dnssec", "ssl_bundle",
})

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
    for item in domains:
        name = item["domain"].lower()
        for dataset, route in DOMAIN_READS:
            pause(PACE_SECONDS)
            try:
                payload = _post(
                    http, f"{route}/{quote(name, safe='')}", auth,
                    tolerate=ACCESS_DISABLED, allow_bare_forbidden=dataset == "ssl_bundle",
                )
            except PollError as exc:
                propagate_throttle(exc)
                records.append(Record(dataset, name, state="failed", error_class=exc.error_class))
                continue
            if payload is _NO_RESPONSE:
                continue
            if payload is None:
                records.append(Record(dataset, name, {"domain": name, "api_access": False}, snapshot=True))
                continue
            if dataset == "ssl_bundle":
                payload = {key: payload[key] for key in ("certificatechain", "publickey") if key in payload}
            else:
                payload = {key: value for key, value in payload.items() if key not in auth}
                # Transport identifiers change on every call.
                payload.pop("requestId", None)
            records.append(Record(dataset, name, {**payload, "domain": name, "api_access": True}, snapshot=True))
    error = unserved_dataset_error(records)
    return Outcome(records, failed=error is not None, error_class=error)


def _domains(http, auth):
    rows, seen, external, start = [], set(), set(), 0
    while True:
        payload = _post(http, "/domain/listAll", auth, extra={"start": start, "includeLabels": "yes"})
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


def _post(http, path, auth, *, extra=None, tolerate=None, allow_bare_forbidden=False):
    response = http.request("POST", HOST + path, json={**auth, **(extra or {})})
    try:
        payload = response.json()
    except PollError:
        payload = None
    code = payload.get("code") if isinstance(payload, dict) else None
    error = status_error(response) if response.status_code != 200 else None
    if error is not None:
        propagate_throttle(error)
        if allow_bare_forbidden and response.status_code == 403 and not code:
            return _NO_RESPONSE
    code = code if isinstance(code, str) and ERROR_CODE.fullmatch(code) else None
    if tolerate and code == tolerate:
        return None
    if code and code.startswith(REJECTED):
        raise status_error(response)
    if response.status_code != 200 or not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        if error is not None:
            raise error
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
