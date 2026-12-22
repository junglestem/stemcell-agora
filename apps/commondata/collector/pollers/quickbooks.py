"""Read-only QuickBooks Online poll for the sandbox company.

Every Intuit object type is read. Queryable types use ``SELECT *`` with no date
window and are paged. Account stays ordered by Name. Other Id-bearing types are
ordered by Id. List entities that Intuit returns as active-only also ask for
inactive rows. ExchangeRate has no Id; a row is the currency pair and AsOfDate.
CompanyInfo and Preferences are the singleton class and are read from their
dedicated endpoints. A production host is refused before any request. A type the
API rejects is recorded as a failed row and the cycle continues. Authentication,
throttle, and transport failures still fail the cycle. Every row is bound to
the realm in the request URL.
"""
import re
from decimal import Decimal

from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import setting
from .qbo_auth import access_pair

MINOR_VERSION = 75
PAGE_SIZE = 1000
# Sandbox and production REST allow 500 requests a minute per realm and 10 a second.
# The gap stays under both. A cycle stops at the per-minute cap and resumes next time.
PACE_SECONDS = 0.12
REQUEST_BUDGET = 500
HOSTS = {"sandbox": "sandbox-quickbooks.api.intuit.com"}
REALM = re.compile(r"[0-9]{1,32}")
# substitutionGroup IntuitObject in IntuitRestServiceDef.xsd, in that order.
# Report is not in the group. Reachability is whatever this credential's calls return.
SCHEMA_ENTITIES = (
    "RecurringTransaction",
    "Customer",
    "CustomerType",
    "Employee",
    "Vendor",
    "OtherName",
    "Estimate",
    "ChangeOrder",
    "SalesOrder",
    "SalesReceipt",
    "PurchaseOrder",
    "Purchase",
    "BillPayment",
    "Payment",
    "CreditMemo",
    "StatementCharge",
    "ChargeCredit",
    "CreditCardPaymentTxn",
    "ReimburseCharge",
    "PaymentMethod",
    "Term",
    "JournalEntry",
    "Transfer",
    "Deposit",
    "Class",
    "TimeActivity",
    "Item",
    "TaxClassification",
    "TaxCode",
    "TaxPayment",
    "TaxReturn",
    "TaxRate",
    "VendorCredit",
    "VendorPrepayment",
    "SalesRep",
    "InventorySite",
    "Task",
    "UserAlert",
    "VendorType",
    "PriceLevel",
    "Company",
    "CompanyInfo",
    "FixedAsset",
    "RefundReceipt",
    "Account",
    "Preferences",
    "Invoice",
    "EmailDeliveryInfo",
    "Department",
    "Bill",
    "Attachable",
    "InventoryAdjustment",
    "BooleanTypeCustomFieldDefinition",
    "CustomFieldDefinition",
    "DateTypeCustomFieldDefinition",
    "NumberTypeCustomFieldDefinition",
    "StringTypeCustomFieldDefinition",
    "Status",
    "SyncActivity",
    "Budget",
    "TaxAgency",
    "TDSMetadata",
    "CompanyCurrency",
    "ExchangeRate",
    "JournalCode",
    "QbdtEntityIdMapping",
    "MasterAccount",
    "Tag",
)
# The query endpoint does not serve this class. Each value is the path under the company.
READ_PATHS = {
    "CompanyInfo": "companyinfo/{realm}",
    "Preferences": "preferences",
}
READS = tuple((name, "read" if name in READ_PATHS else "query") for name in SCHEMA_ENTITIES)
DATASETS = tuple(name.lower() for name in SCHEMA_ENTITIES)
# Account.Name is sortable. Account.Id is filterable only, and #318 ordered Account by Name.
# Ordering Account by Id is a query Intuit can reject, which would settle as a failed fact.
SORT_FIELD = {"Account": "Name"}
# A bare SELECT of these list entities returns active rows. The query guide's all-status
# predicate is the only WHERE this poller adds. Transactions stay unwindowed.
# https://static.developer.intuit.com/output_html/qbo/docs/learn/explore-the-quickbooks-online-api/data-queries.html
ALL_STATUS_ENTITIES = frozenset({
    "Account",
    "Class",
    "CompanyCurrency",
    "Customer",
    "CustomerType",
    "Department",
    "Employee",
    "Item",
    "PaymentMethod",
    "TaxAgency",
    "TaxCode",
    "Term",
    "Vendor",
    "VendorType",
})
_AUTH_FAULTS = {
    "authentication",
    "authenticationfault",
    "authorizationfault",
    "authorizatonfault",
}


class _EntityRefused(Exception):
    """This type is not readable. The cycle keeps the other types."""

    def __init__(self, error_class):
        super().__init__(error_class)
        self.error_class = error_class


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
    pair = access_pair(connection, credentials, realm, now, http)
    headers = {"Authorization": f"Bearer {pair['access_token']}", "Accept": "application/json"}
    secrets = [pair["access_token"], pair["refresh_token"]]
    resume_index, resume_start = _resume(state_cursor)
    records = []
    seen = set()
    made = 0
    position = 0
    pause = sleep or _pause
    for entity, kind in READS:
        if position < resume_index:
            position += 1
            continue
        page_start = resume_start if position == resume_index else 1
        if position != resume_index:
            seen = set()
        while True:
            if made >= REQUEST_BUDGET:
                return Outcome(records, cursor={"index": position, "start": page_start}, secrets=secrets)
            if made:
                pause(PACE_SECONDS)
            try:
                if kind == "read":
                    records.append(_read(http, host, headers, entity, realm))
                    made += 1
                    break
                page, page_start, done = _query_page(
                    http, host, headers, entity, realm, page_start, seen,
                )
                records.extend(page)
                made += 1
                if done:
                    break
            except _EntityRefused as refused:
                records.append(_refused(entity, realm, refused.error_class))
                made += 1
                break
        seen = set()
        position += 1
    return Outcome(records, cursor={"index": 0, "start": 1}, secrets=secrets)


def _resume(state_cursor):
    if not isinstance(state_cursor, dict):
        return 0, 1
    index = state_cursor.get("index")
    start = state_cursor.get("start")
    if type(index) is not int or type(start) is not int:
        return 0, 1
    if index < 0 or index >= len(READS) or start < 1:
        return 0, 1
    return index, start


def _statement(entity, start):
    """One page. No date window. List entities ask for inactive rows. ExchangeRate is not ordered by Id."""
    where = " WHERE Active IN (true, false)" if entity in ALL_STATUS_ENTITIES else ""
    # The documented ExchangeRate row has no Id. ORDERBY Id is not a query for this type.
    order = "" if entity == "ExchangeRate" else f" ORDERBY {SORT_FIELD.get(entity, 'Id')}"
    return f"SELECT * FROM {entity}{where}{order} STARTPOSITION {start} MAXRESULTS {PAGE_SIZE}"


def _query_page(http, host, headers, entity, realm, start, seen):
    payload = _interpret(http.request(
        "GET", _url(host, realm, "query"), headers=headers,
        params={"query": _statement(entity, start), "minorversion": MINOR_VERSION},
    ))
    if not isinstance(payload, dict):
        raise PollError("invalid_response")
    page = payload.get("QueryResponse")
    if not isinstance(page, dict) or "Fault" in page or "fault" in page:
        raise PollError("invalid_response")
    rows = [] if entity not in page or page.get(entity) is None else page[entity]
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
        raise PollError("invalid_response")
    if rows and page.get("startPosition", start) != start:
        raise PollError("invalid_response")
    records = []
    for row in rows:
        if not isinstance(row, dict):
            raise PollError("invalid_response")
        record_id = _record_id(entity, row)
        if record_id in seen:
            raise PollError("invalid_response")
        seen.add(record_id)
        records.append(Record(entity.lower(), record_id, row, scope=_realm_scope(row, realm)))
    done = len(rows) < PAGE_SIZE
    return records, 1 if done else start + len(rows), done


def _record_id(entity, row):
    """ExchangeRate is the currency pair on AsOfDate. Every other query row is its Id."""
    if entity != "ExchangeRate":
        found = row.get("Id")
        if found in (None, ""):
            raise PollError("invalid_response")
        return str(found)
    parts = []
    for key in ("SourceCurrencyCode", "TargetCurrencyCode", "AsOfDate"):
        value = row.get(key)
        if not isinstance(value, str) or value == "" or value != value.strip() or ":" in value:
            raise PollError("invalid_response")
        parts.append(value)
    return ":".join(parts)


def _read(http, host, headers, entity, realm):
    path = READ_PATHS[entity].format(realm=realm)
    payload = _interpret(
        http.request(
            "GET", _url(host, realm, path), headers=headers, params={"minorversion": MINOR_VERSION},
        ),
        missing_is_refusal=True,
    )
    if not isinstance(payload, dict):
        raise PollError("invalid_response")
    body = payload.get(entity)
    if not isinstance(body, dict):
        raise PollError("invalid_response")
    record_id = body.get("Id")
    if record_id in (None, ""):
        record_id = realm
    return Record(entity.lower(), str(record_id), body, scope=_realm_scope(body, realm))


def _interpret(response, *, missing_is_refusal=False):
    """A validation fault or a missing singleton is one type. Auth and server faults stop the cycle."""
    status = response.status_code
    if status == 404 and missing_is_refusal:
        fault = _fault(_maybe_json(response))
        raise _EntityRefused(_fault_class(fault) if fault else "HTTP_404")
    if status in (401, 403):
        fault = _fault(_maybe_json(response))
        if fault is not None and _is_auth(fault):
            raise PollError(_fault_class(fault))
        raise status_error(response)
    if status == 200:
        payload = response.json(parse_float=Decimal)
        fault = _fault(payload)
        if fault is None:
            return payload
        if _is_auth(fault):
            raise PollError(_fault_class(fault))
        if _fault_type(fault).lower() == "validationfault":
            raise _EntityRefused(_fault_class(fault))
        raise PollError(_fault_class(fault))
    if status == 400:
        fault = _fault(_maybe_json(response))
        if fault is not None and _is_auth(fault):
            raise PollError(_fault_class(fault))
        raise _EntityRefused(_fault_class(fault) if fault else "HTTP_400")
    raise status_error(response)


def _maybe_json(response):
    try:
        return response.json(parse_float=Decimal)
    except PollError:
        return None


def _fault(payload):
    if not isinstance(payload, dict):
        return None
    for key in ("Fault", "fault"):
        fault = payload.get(key)
        if isinstance(fault, dict):
            return fault
    if "error" in payload and "type" in payload:
        return payload
    return None


def _fault_type(fault):
    return str(fault.get("type") or fault.get("Type") or "")


def _is_auth(fault):
    return _fault_type(fault).replace(" ", "").lower() in _AUTH_FAULTS


def _fault_class(fault):
    errors = fault.get("Error", fault.get("error"))
    if isinstance(errors, dict):
        errors = [errors]
    chunks = []
    if isinstance(errors, list):
        for error in errors:
            if not isinstance(error, dict):
                continue
            bits = []
            for key in ("Message", "message", "Detail", "detail", "code"):
                value = error.get(key)
                if isinstance(value, str) and value.strip():
                    bits.append(value.strip())
            if bits:
                chunks.append("; ".join(bits))
    if not chunks:
        kind = _fault_type(fault).strip()
        chunks.append(kind or "invalid_response")
    return " | ".join(chunks)[:500]


def _refused(entity, realm, error_class):
    return Record(
        entity.lower(), str(realm), state="failed", error_class=error_class,
        scope={"account": str(realm)},
    )


def _url(host, realm, path):
    return f"https://{host}/v3/company/{realm}/{path}"


def _realm_scope(row, realm):
    """The company this request addressed. A different realm on the row is a conflict."""
    for field in ("RealmId", "realmId"):
        found = row.get(field)
        if found not in (None, "") and str(found) != str(realm):
            raise PollError("conflicting_scope")
    return {"account": str(realm)}


def _pause(seconds):
    import time
    time.sleep(seconds)
