"""Read-only QuickBooks Online poll for the sandbox company.

Queries are ``SELECT *`` for Invoice, Payment (last 30 calendar days), and Account. A production host
is refused before any request. Every row is bound to
the realm in the request URL. A row whose ``RealmId`` names a different company is rejected.
"""
import re
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import setting
from .qbo_auth import access_pair

MINOR_VERSION = 75
PAGE_SIZE = 1000
PAYMENT_DAYS = 30
HOSTS = {"sandbox": "sandbox-quickbooks.api.intuit.com"}
REALM = re.compile(r"[0-9]{1,32}")


ENTITY_QUERIES = (("Invoice", "Id"), ("Payment", "Id"), ("Account", "Name"))
DATASETS = tuple(entity.lower() for entity, _ in ENTITY_QUERIES)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, connection=None):
    realm = setting(settings, "QBO_REALM_ID")
    if not realm:
        raise NotConfigured()
    if not REALM.fullmatch(str(realm)):
        raise PollError("invalid_settings")
    environment = str(setting(settings, "QBO_ENVIRONMENT", "sandbox"))
    host = HOSTS.get(environment)
    if host is None:
        raise PollError("refused_environment")
    try:
        zone = ZoneInfo(str(setting(settings, "QBO_TIME_ZONE", "UTC")))
    except (ValueError, ZoneInfoNotFoundError):
        raise PollError("invalid_settings") from None
    today = now.astimezone(zone).date()
    since = today - timedelta(days=PAYMENT_DAYS - 1)
    window = f" WHERE TxnDate >= '{since.isoformat()}' AND TxnDate <= '{today.isoformat()}'"
    pair = access_pair(connection, credentials, realm, now, http)
    headers = {"Authorization": f"Bearer {pair['access_token']}", "Accept": "application/json"}
    url = f"https://{host}/v3/company/{realm}/query"
    records = []
    for entity, order in ENTITY_QUERIES:
        records.extend(_query(http, url, headers, entity, order, window if entity == "Payment" else "", realm=realm))
    return Outcome(records, secrets=[pair["access_token"], pair["refresh_token"]])


def _query(http, url, headers, entity, order, where="", *, realm):
    seen = set()
    start = 1
    records = []
    while True:
        statement = f"SELECT * FROM {entity}{where} ORDERBY {order} STARTPOSITION {start} MAXRESULTS {PAGE_SIZE}"
        response = http.request("GET", url, headers=headers, params={"query": statement, "minorversion": MINOR_VERSION})
        if response.status_code != 200:
            raise status_error(response)
        payload = response.json(parse_float=Decimal)
        if not isinstance(payload, dict) or "Fault" in payload:
            raise PollError("invalid_response")
        page = payload.get("QueryResponse")
        if not isinstance(page, dict) or "Fault" in page:
            raise PollError("invalid_response")
        rows = page.get(entity, [])
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise PollError("invalid_response")
        if rows and page.get("startPosition", start) != start:
            raise PollError("invalid_response")
        for row in rows:
            if not isinstance(row, dict) or not row.get("Id") or row["Id"] in seen:
                raise PollError("invalid_response")
            seen.add(row["Id"])
            records.append(Record(entity.lower(), str(row["Id"]), row, scope=_realm_scope(row, realm)))
        if len(rows) < PAGE_SIZE:
            return records
        start += len(rows)


def _realm_scope(row, realm):
    """The company this query addressed. A different realm on the row is a conflict."""
    for field in ("RealmId", "realmId"):
        found = row.get(field)
        if found not in (None, "") and str(found) != str(realm):
            raise PollError("conflicting_scope")
    return {"account": str(realm)}
