"""Read-only Plaid poll. The only calls are POST /accounts/get and POST /transactions/sync.

``/accounts/balance/get`` is never called. Each poll syncs from an empty cursor, so a stored cursor
is not used and not written. Only the sandbox host is called.

Every record declares the ``item_id`` verified by ``/accounts/get`` as its account. A transaction
is staged only when its ``account_id`` is one of that item's accounts. ``target_scope.account``
is that item id. An empty binding therefore keeps none of these rows, and a different item's
token cannot publish onto a row bound to this item.
"""
from decimal import Decimal

from apps.commondata.collector.errors import PollError
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials, require_setting, source_id

HOSTS = {"sandbox": "https://sandbox.plaid.com"}
API_VERSION = "2020-09-14"
PAGE_SIZE = 500
MAX_PAGES = 500
RESTARTS = 3
MUTATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
class _Mutated(Exception):
    pass

ITEM_DATASET = "item"
ACCOUNT_DATASET = "account"
TRANSACTION_DATASET = "transaction"

DATASETS = (ITEM_DATASET, ACCOUNT_DATASET, TRANSACTION_DATASET)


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
    account_ids = set()
    records = [Record(ITEM_DATASET, source_id(item, "item", "item_id"), item, scope=scope, snapshot=True)]
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise PollError("invalid_response")
        account_id = row.get("account_id")
        if not isinstance(account_id, str) or not account_id:
            raise PollError("missing_scope")
        account_ids.add(account_id)
        records.append(Record(ACCOUNT_DATASET, source_id(row, index, "account_id"), row, scope=scope, snapshot=True))
    # A sync from the beginning folds additions, edits and removals into current transactions.
    for index, row in enumerate(_sync(http, host, headers, token)):
        account_id = row.get("account_id")
        if not isinstance(account_id, str) or not account_id:
            raise PollError("missing_scope")
        if account_id not in account_ids:
            continue
        records.append(Record(TRANSACTION_DATASET, source_id(row, index, "transaction_id"), row, scope=scope, snapshot=True))
    return Outcome(records, complete_datasets=(ITEM_DATASET, ACCOUNT_DATASET))


def _call(http, host, path, headers, body):
    if path not in ("/accounts/get", "/transactions/sync"):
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
    current, cursor, seen = {}, None, set()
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
                if keep:
                    current[row["transaction_id"]] = row
                else:
                    current.pop(row["transaction_id"], None)
        following, more = page.get("next_cursor"), page.get("has_more")
        if not isinstance(following, str) or not isinstance(more, bool):
            raise PollError("invalid_response")
        if not more:
            return list(current.values())
        if not following or following in seen:
            raise PollError("invalid_response")
        seen.add(following)
        cursor = following
    raise PollError("too_many")
