"""Read-only QuickBooks Online poll for the configured company.

Every Intuit object type is read. Queryable types use ``SELECT *`` with no date
window and are paged, except ExchangeRate. Account stays ordered by Name. Other
Id-bearing types are ordered by Id. List entities that Intuit returns as
active-only also ask for inactive rows. ExchangeRate has no Id; a row is the
currency pair and AsOfDate. Its pages are date windows, the same walk Square
uses for payments, so the offset never grows into Intuit's cap.
A wrapper row also has no top-level Id. Its identity is the Id of the one nested
object, namespaced by that object's key. CompanyInfo and Preferences are the
singleton class and are read from their dedicated endpoints. Every type is
attempted every sweep. There is no skip list: a later realm that returns rows
for a type that was empty or unsupported stages those rows on that sweep.

A type the realm does not contain is the shape of the stored data, not a failed
read. The evidence is the response, recorded on the settled empty fact:
an HTTP 200 with no rows; ValidationFault 4001 whose text says the entity
metadata was not found, the context is invalid, or the entity is not in this
company; fault 9347 (the SKU does not include the type); fault 610 or HTTP 404
for a missing singleton. Any other rejection of a type that did answer — a
parser or property fault, a row with no identity — is a failed row, and the
cycle continues. Authentication, throttle, and transport failures still fail
the cycle, as do a duplicate id on an ordered type and a conflicting realm.

A large unchanged set is not copied again. The first pages are held, and once
an entity has more unchanged rows than ``ELIDE_UNCHANGED_AFTER`` those rows stay
in the store already written. Settlement then advances
``facts_record_current.last_staged_at`` for those source records, the same
column a ditto fact would have written, and the latest fact's ``staged_at`` so
Health still sees a fact inside the cadence window. A smaller set still stages,
so capture can ditto it. A changed row always stages.
ExchangeRate has no stable sort, and a single STARTPOSITION walk outgrows
Intuit's offset cap (LIST-10418, about 380k rows). Each window is one page at
the start of that range. A full page splits the range instead of raising the
offset. A repeated identity inside a window is the same row. A response longer
than the page is that type's catalog: every row is staged and the type is
finished, because the next page would be the same rows. Every row is bound to
the realm in the request URL.

``ALL_STATUS_ENTITIES`` are the stable lists: one upstream id, including inactive
rows. Those rows opt into capture. A transaction, an exchange-rate observation,
and every other occurrence stays append-only. A list is authoritative only after
every page has been read. A request-budget stop keeps the ids already seen and
does not retire anything; the poll that finishes the sweep does, and it still
counts the ids from the earlier pages.
"""
import json
import re
from datetime import date, timedelta, timezone
from decimal import Decimal
from time import monotonic

from apps.commondata.collector.budget import note_secrets
from apps.commondata.collector.errors import BudgetExhausted, NotConfigured, PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.project import guard
from apps.commondata.collector.stage import Outcome, Record, empty_dataset, record_batch
from apps.commondata.collector.window import cutoff

from .common import setting
from .qbo_auth import access_pair, log_response

MINOR_VERSION = 75
PAGE_SIZE = 1000
# Sandbox and production REST allow 500 requests a minute per realm and 10 a second.
# The gap stays under both. A cycle also stops on the wall clock. The request cap
# is a full minute of calls; at this catalog that walk, plus the payload compare
# on each page, holds dispatch past the 300s beat. One minute of work returns
# and the stored cursor continues on the next beat. Nothing is dropped. Health
# keeps a dataset already read on that sweep covered while the slices succeed.
# A failed dataset, and a continuation that itself goes quiet, still surface.
PACE_SECONDS = 0.12
REQUEST_BUDGET = 500
CYCLE_SECONDS = 60
HOSTS = {
    "sandbox": "sandbox-quickbooks.api.intuit.com",
    "production": "quickbooks.api.intuit.com",
}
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
if len(set(DATASETS)) != len(SCHEMA_ENTITIES):
    raise RuntimeError("quickbooks entity names are not unique when lowercased")
DATASET_ENTITIES = {name.lower(): name for name in SCHEMA_ENTITIES}
# Health reads the marker beside the dataset. A settled fact here is shape: the
# query was answered and this realm has no rows, or the fault below says the
# type is not part of this company. It is not a dataset failure.
EMPTY_MARKERS = {name: empty_dataset(name) for name in DATASETS}
# One page of unchanged rows still stages, so a modest catalog can ditto.
# More than that, on one entity, is the production ExchangeRate case: copying
# it again on every cadence is the settlement that fails the sweep. The rows
# already stored stay. Their current-pointer freshness is what Ask reads.
ELIDE_UNCHANGED_AFTER = 1000
# 4001 texts that mean "this entity is not in this company", not "the query
# against a served entity was malformed". Matched on the fault text each sweep.
_SHAPE_4001 = (
    "metadata not found",
    "invalid context declaration",
    "not in this company",
)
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
# One response is the whole catalog. The next page repeats those rows.
# TaxClassification is the authority list in Finance.xsd (India, Malaysia, Exactor).
# A sandbox query with MAXRESULTS 1000 returned 2,243 unique rows (issue #454).
# TaxCode still pages: a US response adds the system codes TAX, NON, and
# CustomSalesTax to the requested page. No other SCHEMA_ENTITIES type is
# documented to ignore paging or to return an unbounded set.
# MAXRESULTS stays on the statement. Without it, a type that honors the clause
# returns Intuit's default of 100.
UNPAGED_ENTITIES = frozenset({"TaxClassification"})
# ExchangeRate has no sortable field. A later page of one unordered query repeats
# rows already staged, and the offset itself is refused once the set is about
# 380k rows (LIST-10418). Windows replace that walk. A repeated identity is still
# the same row. Every ordered type still fails the cycle on a repeated id.
UNORDERED_ENTITIES = frozenset({"ExchangeRate"})
# Same page span as square.WINDOW_DAYS. Read newest first and split full pages.
# STARTPOSITION stays at 1 unless a single day fills the page, and even then the
# next offset stays under RATE_OFFSET_CAP, well below the cap Intuit refuses.
RATE_WINDOW_DAYS = 364
RATE_OFFSET_CAP = 10_000
_AUTH_FAULTS = {
    "authentication",
    "authenticationfault",
    "authorizationfault",
    "authorizatonfault",
}


class _EntityRefused(Exception):
    """This type did not return rows. The cycle keeps the other types.

    ``shape`` is a realm that has no such data. ``shape`` false is a failed read.
    """

    def __init__(self, error_class, *, shape=False):
        super().__init__(error_class)
        self.error_class = error_class
        self.shape = shape


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, connection=None,
         org_node_id=None, rbac_domain=None, integration_key="quickbooks"):
    realm = setting(settings, "QBO_REALM_ID")
    if not realm:
        raise NotConfigured()
    if not REALM.fullmatch(str(realm)):
        raise PollError("invalid_settings")
    environment = str(setting(settings, "QBO_ENVIRONMENT", "sandbox"))
    host = HOSTS.get(environment)
    if host is None:
        raise PollError("refused_environment")
    resume_index, resume_start, sweep, open_ids, trusted, resume_rates = _resume(state_cursor)
    try:
        pair = access_pair(connection, credentials, realm, now, http, environment=environment,
                           integration_key=integration_key)
    except BudgetExhausted:
        # The window was already spent. Keep the page this sweep still owes.
        return _stopped([], resume_index, resume_start, sweep, open_ids, [], trusted, set(), {}, None)
    headers = {"Authorization": f"Bearer {pair['access_token']}", "Accept": "application/json"}
    secrets = [pair["access_token"], pair["refresh_token"]]
    note_secrets(*secrets)
    resume_found = (
        isinstance(state_cursor, dict)
        and state_cursor.get("rate_found") is True
        and READS[resume_index][0] == "ExchangeRate"
    )
    # Ids from earlier polls of this sweep. This poll's rows are not copied in.
    prior_sweep = {key: list(ids) for key, ids in sweep.items()}
    prior_open = list(open_ids)
    records = record_batch()
    seen = set(open_ids)
    made = 0
    error = None
    started = monotonic()
    position = 0
    elided = {}
    refreshed = set()
    refreshed_sources = {}
    pause = sleep or _pause
    threshold = cutoff(now)
    for entity, kind in READS:
        if position < resume_index:
            position += 1
            continue
        page_start = resume_start if position == resume_index else 1
        if position != resume_index:
            seen = set()
            open_ids = []
        pending_same = []
        eliding = False
        returned = 0
        entity_start = page_start
        rate_walk = None
        if entity == "ExchangeRate":
            # A positional cursor from before windowing is an offset past the cap.
            # The walk starts over. Rows already staged stay; this sweep rereads them.
            bookmark = resume_rates if position == resume_index else None
            # A discarded bookmark restarts the walk, so an earlier page's rows
            # are read again. Carry ``found`` only with the queue that saw them.
            found = bool(resume_found and bookmark) if position == resume_index else False
            rate_walk = _RateWalk(now, bookmark, found)
        while True:
            # Stop before the next call. The page already read is staged or elided,
            # and the cursor names the page this sweep still owes.
            if made >= REQUEST_BUDGET or (made and monotonic() - started >= CYCLE_SECONDS):
                # Under the threshold these rows are still staged. Past it they were
                # dropped on purpose, and their ids are already on the open list.
                if not eliding:
                    records.extend(pending_same)
                if error:
                    return Outcome(records, cursor={}, failed=True, error_class=error, secrets=secrets)
                return _stopped(
                    records, position, page_start, sweep, open_ids, secrets, trusted,
                    refreshed, refreshed_sources, rate_walk,
                )
            if made:
                pause(PACE_SECONDS)
            try:
                if kind == "read":
                    records.append(_read(http, host, headers, entity, realm))
                    made += 1
                    break
                if rate_walk is not None:
                    page, raw_count = _query_rate_page(
                        http, host, headers, realm, rate_walk.statement(), seen,
                    )
                    made += 1
                    done, capped = rate_walk.accept(raw_count)
                    if raw_count:
                        returned += raw_count
                else:
                    page, page_start, done = _query_page(
                        http, host, headers, entity, realm, page_start, seen,
                    )
                    made += 1
                in_window = []
                for record in page:
                    if _in_window(record, threshold):
                        in_window.append(record)
                    else:
                        records.append(record)
                if rate_walk is None:
                    returned += len(in_window)
                if entity in ALL_STATUS_ENTITIES:
                    open_ids.extend(record.source_record for record in in_window)
                changed, same = _split_known(
                    connection, org_node_id, rbac_domain, entity, in_window, secrets, integration_key, threshold,
                )
                records.extend(changed)
                if eliding:
                    _note_unchanged(elided, refreshed, refreshed_sources, entity, same)
                else:
                    pending_same.extend(same)
                    if len(pending_same) > ELIDE_UNCHANGED_AFTER:
                        eliding = True
                        _note_unchanged(elided, refreshed, refreshed_sources, entity, pending_same)
                        pending_same = []
                if rate_walk is not None and capped:
                    # A single day filled every legal offset. Keep the rows already
                    # read and record the cap. Do not send the next offset.
                    if not eliding:
                        records.extend(pending_same)
                    records.append(_refused(
                        entity, realm,
                        "pagination offset exceeds the maximum allowed limit; LIST-10418",
                    ))
                    error = "TruncatedExchangeRate"
                    break
                if done:
                    if not eliding:
                        records.extend(pending_same)
                    # A resumed page can add nothing because the earlier pages already
                    # held the rows. That is the end of the list, not an empty catalog.
                    carried = open_ids
                    if entity in ALL_STATUS_ENTITIES:
                        sweep[entity.lower()] = open_ids
                        open_ids = []
                    if rate_walk is not None:
                        if not rate_walk.found:
                            records.append(_shape(entity, realm, {"kind": "empty"}))
                    elif returned == 0 and not carried and entity_start == 1:
                        records.append(_shape(entity, realm, {"kind": "empty"}))
                    break
            except BudgetExhausted:
                # The integration window closed on this call. Same yield as the
                # minute cap above: stage what this sweep already read and name
                # the page it still owes. The next cycle continues there.
                if not eliding:
                    records.extend(pending_same)
                if error:
                    return Outcome(records, cursor={}, failed=True, error_class=error, secrets=secrets)
                return _stopped(
                    records, position, page_start, sweep, open_ids, secrets, trusted,
                    refreshed, refreshed_sources, rate_walk,
                )
            except _EntityRefused as refused:
                if (
                    rate_walk is not None
                    and _offset_capped(refused.error_class)
                    and rate_walk.split_current()
                ):
                    # The window was wider than the cap allows. The halves stay
                    # inside it. This request was made; the next one is the half.
                    made += 1
                    continue
                if refused.shape:
                    records.append(_shape(
                        entity, realm, {"kind": "unsupported", "fault": refused.error_class},
                    ))
                else:
                    records.append(_refused(entity, realm, refused.error_class))
                    error = refused.error_class
                made += 1
                # A fault is not an enumeration. Drop the pages already seen.
                open_ids = []
                break
        seen = set()
        position += 1
    return _finished(
        records, secrets, trusted=trusted, sweep=sweep, prior_sweep=prior_sweep,
        prior_open=prior_open, resume_index=resume_index, resume_start=resume_start,
        elided=elided, refreshed=refreshed, refreshed_sources=refreshed_sources, error=error,
    )


def _resume(state_cursor):
    """Page to continue, lists already finished, the open page's ids, and whether they are complete.

    A cursor from before this bookkeeping, or one that disagrees with itself, still
    resumes the page. It cannot retire: the ids from the pages it did not record are gone.
    The last value is the ExchangeRate window queue, when this page is that entity.
    """
    if not isinstance(state_cursor, dict):
        return 0, 1, {}, [], True, None
    index = state_cursor.get("index")
    start = state_cursor.get("start")
    if type(index) is not int or type(start) is not int or index < 0 or index >= len(READS) or start < 1:
        return 0, 1, {}, [], True, None
    fresh = index == 0 and start == 1 and "sweep" not in state_cursor and "open" not in state_cursor
    if fresh and state_cursor.get("untrusted") is not True:
        return 0, 1, {}, [], True, None
    # A positional ExchangeRate cursor is an offset from before windowing.
    # Restarting the walk keeps the list ids already recorded on the sweep.
    rates = _rate_bookmark(state_cursor, index)
    if READS[index][0] == "ExchangeRate" and rates is None:
        start = 1
    if state_cursor.get("untrusted") is True or not _sweep_ok(state_cursor.get("sweep", {})):
        return index, start, {}, [], False, rates
    if not _ids_ok(state_cursor.get("open", [])):
        return index, start, {}, [], False, rates
    sweep = state_cursor.get("sweep", {})
    open_ids = state_cursor.get("open", [])
    if (start == 1 and open_ids) or (start > 1 and not open_ids):
        return index, start, {}, [], False, rates
    if open_ids and not _list_entity(index):
        return index, start, {}, [], False, rates
    return (
        index, start,
        {key: list(ids) for key, ids in sweep.items()},
        list(open_ids),
        True,
        rates,
    )


def _list_entity(index):
    entity, kind = READS[index]
    return kind == "query" and entity in ALL_STATUS_ENTITIES


def _ids_ok(value):
    if not isinstance(value, list) or len(value) != len(set(value)):
        return False
    return all(type(item) is str and item != "" for item in value)


def _sweep_ok(sweep):
    if not isinstance(sweep, dict):
        return False
    allowed = {name.lower() for name in ALL_STATUS_ENTITIES}
    return all(key in allowed and _ids_ok(ids) for key, ids in sweep.items())


def _stopped(records, index, start, sweep, open_ids, secrets, trusted, refreshed, refreshed_sources, rate_walk=None):
    """The budget closed the sweep early. Nothing read so far may retire a pointer."""
    if not trusted:
        cursor = {"index": index, "start": start, "untrusted": True}
    else:
        cursor = {"index": index, "start": start, "sweep": {key: list(ids) for key, ids in sweep.items()}}
        if open_ids:
            cursor["open"] = list(open_ids)
    if rate_walk is not None and rate_walk.queue:
        cursor["rates"] = rate_walk.pending()
        cursor["start"] = 1
        if rate_walk.found:
            cursor["rate_found"] = True
    return Outcome(
        records, cursor=cursor, secrets=secrets, partial=True, refreshed_datasets=refreshed,
        refreshed_sources=refreshed_sources,
    )


def _finished(records, secrets, *, trusted, sweep, prior_sweep, prior_open, resume_index, resume_start, elided, refreshed, refreshed_sources, error):
    """The sweep walked every type. Lists finished on an earlier poll still count as present.

    Rows left in the store because they were unchanged are not in ``records``.
    Their ids stay on the finished list, so a later retirement still sees them.
    A sweep that resumed keeps ``sweep_grace`` so Health does not call the early
    datasets stale in the beat before the next sweep reads them again.
    """
    done = {"index": 0, "start": 1}
    if resume_index > 0 or resume_start > 1:
        done["sweep_grace"] = True
    if not trusted:
        return Outcome(
            records, cursor=done, secrets=secrets, partial=True, failed=bool(error), error_class=error,
            refreshed_datasets=refreshed, refreshed_sources=refreshed_sources,
        )
    present = {key: list(ids) for key, ids in prior_sweep.items()}
    if prior_open:
        present[READS[resume_index][0].lower()] = list(prior_open)
    for dataset in elided:
        if dataset in sweep:
            have = set(present.get(dataset, ()))
            have.update(sweep[dataset])
            present[dataset] = have
    return Outcome(
        records, cursor=done, secrets=secrets, failed=bool(error), error_class=error,
        complete_datasets=tuple(sweep), present_sources=present, refreshed_datasets=refreshed,
        refreshed_sources=refreshed_sources,
    )


def continuation_covers_aged_datasets(cursor):
    """True when this cursor is one QuickBooks sweep that has not come back around.

    A slice resumes at the saved page and does not revisit datasets already read.
    On the 300-second beat, three slices is a 900-second gap, past the two-beat
    freshness window. The open cursor is that sweep. ``sweep_grace`` is the poll
    that finished a resumed sweep, covering the beat before the next one starts.
    The idle start is a sweep that is waiting for its cadence, not one in progress.
    Health also requires the latest slice to have succeeded inside the window.
    """
    if not isinstance(cursor, dict):
        return False
    if cursor.get("sweep_grace") is True:
        return True
    index = cursor.get("index")
    start = cursor.get("start")
    if type(index) is not int or type(start) is not int:
        return False
    if index < 0 or index >= len(READS) or start < 1:
        return False
    return not (index == 0 and start == 1)


def _in_window(record, threshold):
    from apps.commondata.collector.catalog import admits_record_date

    return admits_record_date("quickbooks", record, threshold)


def exchange_windows(now):
    """Newest ``RATE_WINDOW_DAYS`` first, down to the rolling calendar cutoff.

    Like ``square._windows``, read a bounded range, then the next older
    one, until the floor. The exclusive end is the day after ``now``, so a rate
    dated today is inside the newest window.
    """
    end = now.astimezone(timezone.utc).date() + timedelta(days=1)
    floor = cutoff(now).date()
    windows = []
    while end > floor:
        begin = max(floor, end - timedelta(days=RATE_WINDOW_DAYS))
        windows.append((begin, end))
        if begin <= floor:
            break
        end = begin
    return windows


def rate_statement(begin, end, start=1):
    """One ExchangeRate page. The offset stays under ``RATE_OFFSET_CAP``."""
    return (
        f"SELECT * FROM ExchangeRate WHERE AsOfDate >= '{begin.isoformat()}' "
        f"AND AsOfDate < '{end.isoformat()}' "
        f"STARTPOSITION {start} MAXRESULTS {PAGE_SIZE}"
    )


class _RateWalk:
    """Date windows for ExchangeRate. A full page splits the range.

    ``bookmark`` is the queue still to read. ``found`` is true once any earlier
    poll of this sweep saw a row, so the poll that finishes an empty tail does
    not record an empty catalog over rows already staged.
    """

    def __init__(self, now, bookmark, found):
        self.found = bool(found)
        floor = cutoff(now).date()
        if bookmark and all(date.fromisoformat(begin) >= floor for begin, _, _ in bookmark):
            self.queue = [
                (date.fromisoformat(begin), date.fromisoformat(end), start)
                for begin, end, start in bookmark
            ]
        else:
            self.queue = [(begin, end, 1) for begin, end in exchange_windows(now)]

    def pending(self):
        return [[begin.isoformat(), end.isoformat(), start] for begin, end, start in self.queue]

    def statement(self):
        begin, end, start = self.queue[0]
        return rate_statement(begin, end, start)

    def accept(self, raw_count):
        """Record one page. Return ``(done, capped)``.

        A short page finishes that window. A full page of a wider window splits
        in half and both halves are read from the start, so the offset does not
        grow. A full single day pages forward, and stops before the cap.
        """
        begin, end, start = self.queue.pop(0)
        if raw_count:
            self.found = True
        if raw_count != PAGE_SIZE:
            return not self.queue, False
        if (end - begin).days > 1 and start == 1:
            mid = begin + timedelta(days=(end - begin).days // 2)
            if begin < mid < end:
                self.queue.insert(0, (mid, end, 1))
                self.queue.insert(1, (begin, mid, 1))
                return False, False
        nxt = start + raw_count
        if nxt >= RATE_OFFSET_CAP:
            return False, True
        self.queue.insert(0, (begin, end, nxt))
        return False, False

    def split_current(self):
        """The response was the offset cap. Split this window if it is wider than a day."""
        begin, end, _start = self.queue[0]
        if (end - begin).days <= 1:
            return False
        mid = begin + timedelta(days=(end - begin).days // 2)
        if not begin < mid < end:
            return False
        self.queue.pop(0)
        self.queue.insert(0, (mid, end, 1))
        self.queue.insert(1, (begin, mid, 1))
        return True


def _rate_bookmark(state_cursor, index):
    if READS[index][0] != "ExchangeRate":
        return None
    rates = state_cursor.get("rates")
    if not _rates_ok(rates):
        return None
    return rates


def _rates_ok(value):
    if not isinstance(value, list) or not value:
        return False
    for item in value:
        if not isinstance(item, list) or len(item) != 3:
            return False
        begin, end, start = item
        if type(start) is not int or start < 1 or start >= RATE_OFFSET_CAP:
            return False
        try:
            left = date.fromisoformat(begin)
            right = date.fromisoformat(end)
        except (TypeError, ValueError):
            return False
        if left >= right:
            return False
    return True


def _offset_capped(error_class):
    text = error_class.lower() if isinstance(error_class, str) else ""
    return "list-10418" in text or "pagination offset exceeds" in text


def _statement(entity, start):
    """One page. No date window. List entities ask for inactive rows.

    ``UNORDERED_ENTITIES`` omit ORDERBY. ExchangeRate does not use this
    statement; its pages are ``rate_statement`` windows. ``UNPAGED_ENTITIES``
    ignore the page clauses. The clauses stay so a type that honors MAXRESULTS
    does not fall through to the 100-row default.
    """
    where = " WHERE Active IN (true, false)" if entity in ALL_STATUS_ENTITIES else ""
    order = "" if entity in UNORDERED_ENTITIES else f" ORDERBY {SORT_FIELD.get(entity, 'Id')}"
    return f"SELECT * FROM {entity}{where}{order} STARTPOSITION {start} MAXRESULTS {PAGE_SIZE}"


def _date_column(entity):
    """The catalog clock for this entity. The import stays local: catalog loads this module."""
    from apps.commondata.collector.catalog import record_date_paths

    column = next(iter(record_date_paths("quickbooks", entity.lower())), "")
    if column not in ("TxnDate", "AsOfDate", "MetaData.LastUpdatedTime"):
        raise PollError("invalid_settings")
    return column


def _bound_literals(column, start, end):
    """Inclusive calendar bounds. The literals are ``date.isoformat`` only."""
    if (start is not None and not isinstance(start, date)) or (end is not None and not isinstance(end, date)):
        raise PollError("invalid_settings")
    if column in ("TxnDate", "AsOfDate"):
        low = f"'{start.isoformat()}'" if start is not None else None
        high = f"'{end.isoformat()}'" if end is not None else None
        return low, high, "<="
    low = f"'{start.isoformat()}T00:00:00-00:00'" if start is not None else None
    if end is None:
        return low, None, "<"
    return low, f"'{(end + timedelta(days=1)).isoformat()}T00:00:00-00:00'", "<"


def _bounded_statement(entity, start, end, position):
    """One page of a date-bounded query. No user text is interpolated."""
    if isinstance(position, bool) or not isinstance(position, int) or position < 1:
        raise PollError("invalid_settings")
    column = _date_column(entity)
    low, high, high_op = _bound_literals(column, start, end)
    parts = []
    if low is not None:
        parts.append(f"{column} >= {low}")
    if high is not None:
        parts.append(f"{column} {high_op} {high}")
    if not parts:
        raise PollError("invalid_settings")
    pred = " AND ".join(parts)
    if entity in ALL_STATUS_ENTITIES:
        pred = f"{pred} AND Active IN (true, false)"
    order = "" if entity in UNORDERED_ENTITIES else f" ORDERBY {SORT_FIELD.get(entity, 'Id')}"
    return (
        f"SELECT * FROM {entity} WHERE {pred}{order} "
        f"STARTPOSITION {position} MAXRESULTS {PAGE_SIZE}"
    )


def _catalog_day(entity, row):
    from apps.commondata.collector.catalog import record_date_paths

    payload = row if isinstance(row, dict) else {}
    if entity != "ExchangeRate" and payload.get("Id") in (None, ""):
        child = _wrapper_child(payload)
        if child is not None:
            _, payload = child
    for path in record_date_paths("quickbooks", entity.lower()):
        value = payload
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if isinstance(value, str) and len(value) >= 10:
            try:
                return date.fromisoformat(value[:10])
            except ValueError:
                return None
    return None


def read_bounded(credentials, settings, *, http, now, dataset, start, end, deadline, connection=None,
                 sleep=None, page_cap=50, current=False):
    """One bounded read of dated documents or current references. Nothing is staged.

    A token refresh may store the rotated OAuth pair. That is the existing
    auth path. No fact is inserted.
    """
    if start is not None and end is not None and end < start:
        return [], True, ""
    entity = DATASET_ENTITIES.get(dataset)
    if entity is None or entity in READ_PATHS or (current and dataset not in {"item", "account"}):
        raise PollError("invalid_settings")
    if monotonic() >= deadline:
        return [], False, "budget"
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
        pair = access_pair(
            connection, credentials, str(realm), now, http, environment=environment,
        )
    except BudgetExhausted:
        return [], False, "budget"
    headers = {"Authorization": f"Bearer {pair['access_token']}", "Accept": "application/json"}
    pause = sleep or _pause
    seen = set()
    records = []
    position = 1
    pages = 0
    while True:
        if monotonic() >= deadline:
            return records, False, "budget"
        if pages >= page_cap:
            return records, False, "pages"
        if pages:
            pause(min(PACE_SECONDS, max(0, deadline - monotonic())))
            if monotonic() >= deadline:
                return records, False, "budget"
        statement = _statement(entity, position) if current else _bounded_statement(entity, start, end, position)
        try:
            page, position, done = _query_statement(
                http, host, headers, entity, realm, statement, position, seen,
            )
        except BudgetExhausted:
            return records, False, "budget"
        except _EntityRefused as exc:
            if not current:
                raise
            raise PollError(exc.error_class) from exc
        for record in page:
            day = None if current else _catalog_day(entity, record.payload)
            if day is None or ((start is None or day >= start) and (end is None or day <= end)):
                records.append(record)
        pages += 1
        if done:
            return records, True, ""


def _query_page(http, host, headers, entity, realm, start, seen):
    return _query_statement(http, host, headers, entity, realm, _statement(entity, start), start, seen)


def _query_statement(http, host, headers, entity, realm, statement, start, seen):
    payload = _interpret(http.request(
        "GET", _url(host, realm, "query"), headers=headers,
        params={"query": statement, "minorversion": MINOR_VERSION},
    ), entity)
    if not isinstance(payload, dict):
        raise PollError("invalid_response")
    page = payload.get("QueryResponse")
    if not isinstance(page, dict) or "Fault" in page or "fault" in page:
        raise PollError("invalid_response")
    rows = [] if entity not in page or page.get(entity) is None else page[entity]
    if not isinstance(rows, list):
        raise PollError("invalid_response")
    if rows and page.get("startPosition", start) != start:
        raise PollError("invalid_response")
    records = []
    added = 0
    for row in rows:
        # A misshapen row fails this type. It must not end the cycle.
        if not isinstance(row, dict):
            raise _EntityRefused("invalid_response")
        record_id = _record_id(entity, row)
        if record_id in seen:
            # The same id on an ordered type is a broken page and fails the cycle.
            # ExchangeRate has no stable order, so this is the row from an earlier page.
            if entity not in UNORDERED_ENTITIES:
                raise PollError("invalid_response")
            _realm_scope(row, realm)
            continue
        seen.add(record_id)
        added += 1
        records.append(Record(
            entity.lower(), record_id, row, scope=_realm_scope(row, realm),
            snapshot=True,
        ))
    # A short page ends a paged type. A longer page is the catalog: the endpoint
    # ignored MAXRESULTS, and the next request would repeat these ids. A known
    # unpaged type is finished even when that catalog is exactly one page long.
    # An unordered page that adds no identity is the end of that set.
    done = (
        len(rows) != PAGE_SIZE
        or entity in UNPAGED_ENTITIES
        or (entity in UNORDERED_ENTITIES and added == 0)
    )
    return records, 1 if done else start + len(rows), done


def _query_rate_page(http, host, headers, realm, statement, seen):
    """One ExchangeRate window. The raw row count includes identities already staged.

    A full page splits even when every row was already seen. Dropping those
    duplicates must not look like the end of the window.
    """
    start = int(statement.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
    payload = _interpret(http.request(
        "GET", _url(host, realm, "query"), headers=headers,
        params={"query": statement, "minorversion": MINOR_VERSION},
    ), "ExchangeRate")
    if not isinstance(payload, dict):
        raise PollError("invalid_response")
    page = payload.get("QueryResponse")
    if not isinstance(page, dict) or "Fault" in page or "fault" in page:
        raise PollError("invalid_response")
    rows = [] if page.get("ExchangeRate") is None else page["ExchangeRate"]
    if not isinstance(rows, list):
        raise PollError("invalid_response")
    if rows and page.get("startPosition", start) != start:
        raise PollError("invalid_response")
    records = []
    for row in rows:
        if not isinstance(row, dict):
            raise _EntityRefused("invalid_response")
        record_id = _record_id("ExchangeRate", row)
        if record_id in seen:
            _realm_scope(row, realm)
            continue
        seen.add(record_id)
        records.append(Record(
            "exchangerate", record_id, row, scope=_realm_scope(row, realm), snapshot=True,
        ))
    return records, len(rows)


def _record_id(entity, row):
    """The row's identity. No identity fails this type; the cycle keeps the others.

    ExchangeRate is the currency pair on AsOfDate, and a top-level Id on that row
    is not a substitute. Every other row is its top-level Id. A wrapper has none:
    exactly one nested object carries the Id, and the identity is that object's
    key and Id, for example ``Bill:20``. The staged payload stays the whole row.
    """
    found = _source_id(entity, row)
    if found is None:
        raise _EntityRefused("invalid_response")
    return found


def _source_id(entity, row):
    if entity == "ExchangeRate":
        return _exchange_rate_id(row)
    plain = _plain_id(row)
    if plain is not None:
        return plain
    return _wrapper_id(row)


def _plain_id(row):
    found = row.get("Id")
    if found in (None, ""):
        return None
    return str(found)


def _wrapper_child(row):
    """The single nested object that carries an Id. Several, or none, is not an identity."""
    found = []
    for key, value in row.items():
        if isinstance(value, dict) and _plain_id(value) is not None:
            found.append((key, value))
    if len(found) != 1:
        return None
    return found[0]


def _wrapper_id(row):
    child = _wrapper_child(row)
    if child is None:
        return None
    key, nested = child
    return f"{key}:{_plain_id(nested)}"


def _exchange_rate_id(row):
    parts = []
    for key in ("SourceCurrencyCode", "TargetCurrencyCode", "AsOfDate"):
        value = row.get(key)
        if not isinstance(value, str) or value == "" or value != value.strip() or ":" in value:
            raise _EntityRefused("invalid_response")
        parts.append(value)
    return ":".join(parts)


def _read(http, host, headers, entity, realm):
    path = READ_PATHS[entity].format(realm=realm)
    payload = _interpret(
        http.request(
            "GET", _url(host, realm, path), headers=headers, params={"minorversion": MINOR_VERSION},
        ),
        entity, missing_is_refusal=True,
    )
    if not isinstance(payload, dict):
        raise PollError("invalid_response")
    body = payload.get(entity)
    if not isinstance(body, dict):
        raise PollError("invalid_response")
    record_id = _source_id(entity, body)
    if record_id is None:
        record_id = str(realm)
    return Record(entity.lower(), record_id, body, scope=_realm_scope(body, realm), snapshot=True)


def _interpret(response, operation, *, missing_is_refusal=False):
    """A validation fault or a missing singleton is one type. Auth and server faults stop the cycle.

    Some of those per-type faults are the shape of this realm, not a failed read.
    ``_refuse`` records which. The cycle still continues either way.
    """
    log_response(response, operation)
    status = response.status_code
    if status == 404 and missing_is_refusal:
        raise _refuse(_fault(_maybe_json(response)), missing=True)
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
            raise _refuse(fault)
        raise PollError(_fault_class(fault))
    if status == 400:
        fault = _fault(_maybe_json(response))
        if fault is not None and _is_auth(fault):
            raise PollError(_fault_class(fault))
        raise _refuse(fault)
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


def _refuse(fault, *, missing=False):
    """One type rejected. Shape when the fault says this realm has no such data."""
    if fault is None:
        error_class = "HTTP_404" if missing else "HTTP_400"
    else:
        error_class = _fault_class(fault)
    return _EntityRefused(error_class, shape=_is_shape(fault, missing=missing))


def _is_shape(fault, *, missing=False):
    """True when this response is the stored shape, not a failed read.

    Evidence, matched on the fault from this response:
    a missing singleton with no fault body (HTTP 404);
    fault 9347, the SKU does not include the type;
    fault 610 whose text says the singleton was not found or is not available;
    fault 4001 whose text says the entity metadata was not found, the context
    declaration is invalid, or the entity is not in this company.
    A 4001 that only says "not available", and any other parser or property
    fault, stays a failed read. LIST-10418 is a paging failure, not shape.
    """
    if fault is None:
        return missing
    return _shape_fault_text(_fault_class(fault), code=_fault_code(fault))


def shape_observation(error_class, shape_kind, shape_fault):
    """Health's reading of one stored fact. None when the fact is not shape.

    The empty marker carries ``shape.kind`` from the response that settled it.
    A failed fact written before that marker still carries the fault text.
    Neither path is an entity skip list: a later response with rows is a
    later fact, and this function does not match it.
    """
    if shape_kind == "empty":
        return "empty"
    if shape_kind == "unsupported":
        return shape_fault or "unsupported"
    if _shape_fault_text(error_class):
        return error_class
    return None


_CODE = re.compile(r"(?:^|\D)(\d+)(?:\D|$)")


def _shape_fault_text(error_class, *, code=""):
    """True when this stored fault text is the realm's shape, not a failed read.

    Phrases match without a code so a fact stored before the code was kept
    still classifies. LIST-10418 is excluded first: that text is the offset
    cap, and it can share a 4001 code with a real validation fault.
    """
    if _offset_capped(error_class):
        return False
    text = error_class.lower() if isinstance(error_class, str) else ""
    if not text and not code:
        return False
    codes = {str(code)} if code not in (None, "") else set()
    if text:
        codes.update(_CODE.findall(text))
    if "9347" in codes or re.search(r"\bsku\b", text):
        return True
    if "610" in codes and ("not found" in text or "not available" in text):
        return True
    return any(phrase in text for phrase in _SHAPE_4001)


def _fault_code(fault):
    errors = fault.get("Error", fault.get("error"))
    if isinstance(errors, dict):
        errors = [errors]
    if not isinstance(errors, list):
        return ""
    for error in errors:
        if not isinstance(error, dict):
            continue
        code = error.get("code")
        if code not in (None, ""):
            return str(code).strip()
    return ""


def _shape(entity, realm, evidence):
    """Settled empty evidence. The next sweep that returns rows stages those rows."""
    return Record(
        entity.lower(), str(realm), {"shape": evidence},
        scope={"account": str(realm)}, empty=True,
    )


def _note_unchanged(elided, refreshed, sources, entity, records):
    """Rows compared and left in place. Their ids are the freshness write.

    A status list also keeps the ids so the poll that finishes the sweep still
    presents them. ExchangeRate is not one of those lists; its ids are not
    stored on the cursor.
    """
    if not records:
        return
    dataset = entity.lower()
    refreshed.add(dataset)
    sources.setdefault(dataset, set()).update(record.source_record for record in records)
    _remember_same(elided, entity, records)


def _remember_same(elided, entity, records):
    """Ids a finished list must still present, because those rows were not re-staged."""
    if entity not in ALL_STATUS_ENTITIES:
        return
    elided.setdefault(entity.lower(), set()).update(record.source_record for record in records)


def _split_known(connection, org_node_id, rbac_domain, entity, records, secrets, integration_key, threshold):
    """Rows whose guarded payload already matches the stored fact, and the rest.

    No connection, no org, or an empty page: everything is new. The comparison
    is this response against the fact already stored. It is not an entity list.
    """
    if connection is None or org_node_id is None or not records:
        return list(records), []
    dataset = entity.lower()
    ids = [record.source_record for record in records]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT c.source_record, f.payload::text
            FROM public.facts_record_current c
            JOIN public.facts_fact f ON f.id = c.fact_id
            JOIN public.facts_endpoint e ON e.id = c.endpoint_id
            WHERE e.integration_key = %s
              AND e.dataset = %s
              AND e.org_node_id = %s
              AND e.rbac_domain = %s
              AND c.source_record = ANY(%s)
              AND COALESCE(f.captured_at, LEAST(f.staged_at, f.observed_at)) >= %s
        """, (integration_key, dataset, org_node_id, rbac_domain, ids, threshold))
        stored = {source: payload for source, payload in cursor.fetchall()}
    changed, same = [], []
    for record in records:
        text = stored.get(record.source_record)
        if text is not None and _same_payload(text, record.payload, secrets):
            same.append(record)
        else:
            changed.append(record)
    return changed, same


def _same_payload(stored_text, fresh, secrets):
    try:
        stored = json.loads(stored_text)
    except (TypeError, ValueError):
        return False
    return guard(fresh if fresh is not None else {}, secrets) == stored


def _url(host, realm, path):
    return f"https://{host}/v3/company/{realm}/{path}"


def _realm_scope(row, realm):
    """The company this request addressed. A different realm on the row is a conflict.

    A wrapper has no top-level Id, and its realm is on the nested transaction.
    """
    _reject_other_realm(row, realm)
    if _plain_id(row) is None:
        child = _wrapper_child(row)
        if child is not None:
            _reject_other_realm(child[1], realm)
    return {"account": str(realm)}


def _reject_other_realm(row, realm):
    for field in ("RealmId", "realmId"):
        found = row.get(field)
        if found not in (None, "") and str(found) != str(realm):
            raise PollError("conflicting_scope")


def _pause(seconds):
    import time
    time.sleep(seconds)
