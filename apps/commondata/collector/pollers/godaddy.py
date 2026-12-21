"""Read-only GoDaddy poll. Domains are paged; each zone is read whole with GET /records.

The Moab adapter asked only for A, CNAME, and MX. This poll asks for the whole zone so every
record type the API returns is staged. Requests are paced by the injected sleep.
"""
import re
from urllib.parse import quote

from apps.commondata.collector.errors import PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials

HOST = "https://api.godaddy.com"
PAGE_SIZE = 1000
PACE_SECONDS = 1.1
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")

DOMAIN_DATASET = "domain"
DNS_RECORD_DATASET = "dns_record"

DATASETS = (DOMAIN_DATASET, DNS_RECORD_DATASET)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "GODADDY_API_KEY", "GODADDY_API_SECRET")
    headers = {
        "Authorization": f"sso-key {credentials['GODADDY_API_KEY']}:{credentials['GODADDY_API_SECRET']}",
        "Accept": "application/json",
    }
    pause = sleep or _pause
    domains = _domains(http, headers)
    records = [Record(DOMAIN_DATASET, row["domain"].lower(), row) for row in domains]
    for row in domains:
        pause(PACE_SECONDS)
        name = row["domain"].lower()
        if not NAME.fullmatch(name):
            raise PollError("invalid_response")
        for item_index, item in enumerate(_get(http, headers, f"/v1/domains/{quote(name, safe='')}/records", missing_ok=True)):
            if not isinstance(item, dict):
                raise PollError("invalid_response")
            records.append(Record(DNS_RECORD_DATASET, f"{name}:{item.get('type')}:{item.get('name')}:{item_index}", item))
    return Outcome(records)


def _domains(http, headers):
    rows, seen, marker = [], set(), None
    while True:
        params = {"limit": PAGE_SIZE}
        if marker:
            params["marker"] = marker
        page = _get(http, headers, "/v1/domains", params=params)
        if len(page) > PAGE_SIZE:
            raise PollError("invalid_response")
        for item in page:
            if not isinstance(item, dict) or not isinstance(item.get("domain"), str):
                raise PollError("invalid_response")
            name = item["domain"].lower()
            if name in seen or not NAME.fullmatch(name):
                raise PollError("invalid_response")
            seen.add(name)
            rows.append(item)
        if len(page) < PAGE_SIZE:
            return rows
        marker = page[-1]["domain"]


def _get(http, headers, path, *, params=None, missing_ok=False):
    response = http.request("GET", HOST + path, headers=headers, params=params)
    if missing_ok and response.status_code == 404:
        return []
    if response.status_code != 200:
        raise status_error(response)
    payload = response.json()
    if not isinstance(payload, list):
        raise PollError("invalid_response")
    return payload


def _pause(seconds):
    import time
    time.sleep(seconds)
