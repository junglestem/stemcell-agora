"""Read-only Plaid poll.

The calls are POST /accounts/get, POST /accounts/balance/get, POST /liabilities/get, and
POST /transactions/sync. Sandbox and production hosts are both accepted. Each poll syncs
from an empty cursor, so a stored cursor is not used and not written.

Every record declares the ``item_id`` verified by ``/accounts/get`` as its account.
``target_scope.account`` is that item id. An empty binding therefore keeps none of these
rows, and a different item's token cannot publish onto a row bound to this item. A
transaction or removal is staged for every account the sync returns, including an
``account_id`` that ``/accounts/get`` did not list.

``/accounts/balance/get`` stages each account's real-time balance. ``/liabilities/get``
stages each credit, mortgage, student, closed-end loan, and line-of-credit object, and
each APR on those objects. A refusal from either call (the product is not on the Item,
or the institution does not answer) is one failed row and the rest of the poll continues.
A throttle still fails the poll.
"""
from decimal import Decimal

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials, require_setting, source_id

HOSTS = {
    "sandbox": "https://sandbox.plaid.com",
    "production": "https://production.plaid.com",
}
API_VERSION = "2020-09-14"
PAGE_SIZE = 500
MAX_PAGES = 500
RESTARTS = 3
MUTATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
PATHS = ("/accounts/get", "/accounts/balance/get", "/liabilities/get", "/transactions/sync")
OPTIONAL_PATHS = ("/accounts/balance/get", "/liabilities/get")
LIABILITY_KINDS = ("credit", "mortgage", "student", "loan", "line_of_credit")


class _Mutated(Exception):
    pass

ITEM_DATASET = "item"
ACCOUNT_DATASET = "account"
BALANCE_DATASET = "balance"
TRANSACTION_DATASET = "transaction"
REMOVED_TRANSACTION_DATASET = "removed_transaction"
LIABILITY_DATASET = "liability"
LIABILITY_APR_DATASET = "liability_apr"

DATASETS = (
    ITEM_DATASET,
    ACCOUNT_DATASET,
    BALANCE_DATASET,
    TRANSACTION_DATASET,
    REMOVED_TRANSACTION_DATASET,
    LIABILITY_DATASET,
    LIABILITY_APR_DATASET,
)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "PLAID_ACCESS_TOKEN")
    require_credentials(credentials, "PLAID_CLIENT_ID", "PLAID_SECRET")
    environment = str(require_setting(settings, "PLAID_ENVIRONMENT")).lower()
    host = HOSTS.get(environment)
    if host is None:
        raise PollError("refused_environment")
    headers = {
        "PLAID-CLIENT-ID": credentials["PLAID_CLIENT_ID"],
        "PLAID-SECRET": credentials["PLAID_SECRET"],
        "Plaid-Version": API_VERSION,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    token = credentials["PLAID_ACCESS_TOKEN"]
    accounts = _call(http, host, "/accounts/get", headers, {"access_token": token})
    rows, item = accounts.get("accounts"), accounts.get("item") or {}
    if not isinstance(rows, list) or not isinstance(item, dict):
        raise PollError("invalid_response")
    item_id = item.get("item_id")
    if not isinstance(item_id, str) or not item_id:
        raise PollError("missing_scope")
    scope = {"account": item_id}
    records = [Record(ITEM_DATASET, source_id(item, "item", "item_id"), item, scope=scope, snapshot=True)]
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise PollError("invalid_response")
        account_id = row.get("account_id")
        if not isinstance(account_id, str) or not account_id:
            raise PollError("missing_scope")
        records.append(Record(ACCOUNT_DATASET, source_id(row, index, "account_id"), row, scope=scope, snapshot=True))
    balance_ok = _stage_balance(records, http, host, headers, token, scope)
    liability_ok = _stage_liabilities(records, http, host, headers, token, scope)
    transactions, removed = _sync(http, host, headers, token)
    for index, row in enumerate(transactions):
        _require_account(row)
        records.append(Record(
            TRANSACTION_DATASET, source_id(row, index, "transaction_id"), row, scope=scope, snapshot=True,
        ))
    for index, row in enumerate(removed):
        _require_account(row)
        records.append(Record(
            REMOVED_TRANSACTION_DATASET, source_id(row, index, "transaction_id"), row, scope=scope, snapshot=True,
        ))
    complete = [ITEM_DATASET, ACCOUNT_DATASET, TRANSACTION_DATASET, REMOVED_TRANSACTION_DATASET]
    if balance_ok:
        complete.append(BALANCE_DATASET)
    if liability_ok:
        complete.extend((LIABILITY_DATASET, LIABILITY_APR_DATASET))
    return Outcome(records, complete_datasets=tuple(complete))


def _require_account(row):
    account_id = row.get("account_id")
    if not isinstance(account_id, str) or not account_id:
        raise PollError("missing_scope")


def _stage_balance(records, http, host, headers, token, scope):
    try:
        page = _call(http, host, "/accounts/balance/get", headers, {"access_token": token})
        found = _balance_records(page, scope)
    except PollError as exc:
        propagate_throttle(exc)
        records.append(Record(BALANCE_DATASET, "poll", state="failed", error_class=exc.error_class, scope=scope))
        return False
    records.extend(found)
    return True


def _balance_records(page, scope):
    rows = page.get("accounts") if isinstance(page, dict) else None
    if not isinstance(rows, list):
        raise PollError("invalid_response")
    staged = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise PollError("invalid_response")
        staged.append(Record(BALANCE_DATASET, source_id(row, index, "account_id"), row, scope=scope, snapshot=True))
    return staged


def _stage_liabilities(records, http, host, headers, token, scope):
    try:
        page = _call(http, host, "/liabilities/get", headers, {"access_token": token})
        found = _liability_records(page, scope)
    except PollError as exc:
        propagate_throttle(exc)
        records.append(Record(LIABILITY_DATASET, "poll", state="failed", error_class=exc.error_class, scope=scope))
        return False
    records.extend(found)
    return True


def _liability_records(page, scope):
    body = page.get("liabilities") if isinstance(page, dict) else None
    if not isinstance(body, dict):
        raise PollError("invalid_response")
    staged = []
    for kind in LIABILITY_KINDS:
        rows = body.get(kind, [])
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            raise PollError("invalid_response")
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise PollError("invalid_response")
            source = source_id(row, f"{kind}-{index}", "account_id")
            staged.append(Record(LIABILITY_DATASET, source, row, scope=scope, snapshot=True))
            staged.extend(_apr_records(row, source, scope))
    return staged


def _apr_records(row, account_source, scope):
    aprs = row.get("aprs")
    if aprs is None:
        return []
    if not isinstance(aprs, list):
        raise PollError("invalid_response")
    staged = []
    for index, apr in enumerate(aprs):
        if not isinstance(apr, dict):
            raise PollError("invalid_response")
        staged.append(Record(
            LIABILITY_APR_DATASET, f"{account_source}:{index}", apr, scope=scope, snapshot=True,
        ))
    return staged


def _call(http, host, path, headers, body):
    if path not in PATHS:
        raise PollError("refused_path")
    response = http.request("POST", host + path, headers=headers, json=body)
    try:
        page = response.json(parse_float=Decimal)
    except PollError:
        page = None
    if response.status_code != 200:
        code = page.get("error_code") if isinstance(page, dict) else None
        if code == MUTATION:
            raise _Mutated
        if path in OPTIONAL_PATHS and isinstance(code, str) and code:
            raise PollError(code)
        raise status_error(response)
    if not isinstance(page, dict):
        raise PollError("invalid_response")
    return page


def _sync(http, host, headers, token):
    for _ in range(RESTARTS):
        try:
            return _sync_once(http, host, headers, token)
        except _Mutated:
            continue
    raise PollError("mutation")


def _sync_once(http, host, headers, token):
    current, removed, cursor, seen = {}, {}, None, set()
    for _ in range(MAX_PAGES):
        body = {"access_token": token, "count": PAGE_SIZE}
        if cursor:
            body["cursor"] = cursor
        page = _call(http, host, "/transactions/sync", headers, body)
        for key, keep in (("added", True), ("modified", True), ("removed", False)):
            rows = page.get(key)
            if not isinstance(rows, list):
                raise PollError("invalid_response")
            for row in rows:
                if not isinstance(row, dict) or not row.get("transaction_id"):
                    raise PollError("invalid_response")
                transaction_id = row["transaction_id"]
                if keep:
                    current[transaction_id] = row
                    removed.pop(transaction_id, None)
                else:
                    current.pop(transaction_id, None)
                    removed[transaction_id] = row
        following, more = page.get("next_cursor"), page.get("has_more")
        if not isinstance(following, str) or not isinstance(more, bool):
            raise PollError("invalid_response")
        if not more:
            return list(current.values()), list(removed.values())
        if not following or following in seen:
            raise PollError("invalid_response")
        seen.add(following)
        cursor = following
    raise PollError("too_many")
