"""Read-only Plaid poll.

The calls are POST /accounts/get, POST /accounts/balance/get, POST /liabilities/get, and
POST /transactions/sync. Sandbox and production hosts are both accepted. Each poll syncs
from an empty cursor, so a stored cursor is not used and not written. The path allowlist
is unchanged.

One integration holds a set of Items. ``PLAID_ITEMS`` names each item and the vault key
of that item's access token (``PLAID_ACCESS_TOKEN:<item id>``). Vault resolution wins
over the environment, and there is no shared token applied to every item. A legacy
``PLAID_ITEM_ID`` plus ``PLAID_ACCESS_TOKEN`` is the one-element set, so a row that has
not been rewritten keeps polling the same token.

Every record declares the ``item_id`` verified by ``/accounts/get`` as its account.
``target_scope.account`` lists those item ids. An empty binding therefore keeps none of
these rows, and a token for a different item cannot publish onto an item it was not
bound to. A transaction or removal is staged for every account the sync returns,
including an ``account_id`` that ``/accounts/get`` did not list.

``/accounts/balance/get`` stages each account's real-time balance. ``/liabilities/get``
stages each credit, mortgage, student, closed-end loan, and line-of-credit object, and
each APR on those objects. A refusal from either call (the product is not on the Item,
or the institution does not answer) is one failed row and the rest of that item continues.
One item's failure is recorded against that item and does not drop or retire the other
items. A throttle of the only item still fails the poll. A throttle of one item among
several is that item's failure, so the others still stage.
"""
import json
from decimal import Decimal

from apps.commondata.collector.errors import NotConfigured, PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials, require_setting, setting, source_id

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
OPTIONAL_PRODUCT_REFUSALS = frozenset({"PRODUCT_NOT_READY", "PRODUCTS_NOT_SUPPORTED", "PRODUCT_NOT_ENABLED"})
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

LEGACY_TOKEN = "PLAID_ACCESS_TOKEN"
ITEMS_SETTING = "PLAID_ITEMS"


def token_name(item_id):
    """Vault name for one Item's access token. The legacy shared name is not this."""
    return f"{LEGACY_TOKEN}:{item_id}"


def explicit_items(settings):
    """True when settings carry ``PLAID_ITEMS``, including an empty list."""
    return isinstance(_items_value(settings), list)


def item_specs(settings):
    """The linked items, in stored order.

    An explicit ``PLAID_ITEMS`` list is the set, even when it is empty. Otherwise a
    legacy ``PLAID_ITEM_ID`` is the one-element set on ``PLAID_ACCESS_TOKEN``.
    """
    raw = _items_value(settings)
    if isinstance(raw, list):
        return _dedupe(_specs_from(raw))
    item_id = setting(settings, "PLAID_ITEM_ID")
    if isinstance(item_id, str) and item_id:
        return [{"item_id": item_id, "credential": LEGACY_TOKEN}]
    return []


def item_ids(settings):
    return [spec["item_id"] for spec in item_specs(settings)]


def credential_names(declared, settings=None):
    """Credential names the scheduler resolves. Per-item vault keys are included."""
    names = list(dict.fromkeys(declared or ()))
    if not isinstance(settings, dict):
        return tuple(names)
    for spec in item_specs(settings):
        if spec["credential"] not in names:
            names.append(spec["credential"])
    return tuple(names)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "PLAID_CLIENT_ID", "PLAID_SECRET")
    environment = str(require_setting(settings, "PLAID_ENVIRONMENT")).lower()
    host = HOSTS.get(environment)
    if host is None:
        raise PollError("refused_environment")
    specs = item_specs(settings)
    if not specs:
        if explicit_items(settings) or not _token_for(credentials, {"credential": LEGACY_TOKEN}, sole=True):
            raise NotConfigured()
        specs = [{"item_id": None, "credential": LEGACY_TOKEN}]
    headers = {
        "PLAID-CLIENT-ID": credentials["PLAID_CLIENT_ID"],
        "PLAID-SECRET": credentials["PLAID_SECRET"],
        "Plaid-Version": API_VERSION,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    records = []
    completed = []
    failures = []
    sole = len(specs) == 1
    for spec in specs:
        token = _token_for(credentials, spec, sole=sole)
        if not token:
            if sole:
                raise NotConfigured()
            failures.append(PollError("missing_credential"))
            records.append(_failed_item(spec, "missing_credential"))
            continue
        try:
            item_records, item_complete = _poll_item(http, host, headers, token, spec.get("item_id"))
        except PollError as exc:
            if sole:
                raise
            propagate_throttle(exc)
            failures.append(exc)
            records.append(_failed_item(spec, exc.error_class))
            continue
        records.extend(item_records)
        completed.append(item_complete)
    error = failures[-1].error_class if failures else next(
        (
            record.error_class for record in records
            if record.state == "failed"
            and not (
                record.dataset in (BALANCE_DATASET, LIABILITY_DATASET)
                and record.error_class in OPTIONAL_PRODUCT_REFUSALS
            )
            # Liabilities requires separate product access.
            and not (record.dataset == LIABILITY_DATASET and record.error_class == "INVALID_PRODUCT")
        ),
        None,
    )
    if failures:
        return Outcome(records, failed=True, error_class=error)
    shared = set(completed[0])
    for names in completed[1:]:
        shared &= set(names)
    complete = [name for name in DATASETS if name in shared]
    return Outcome(records, complete_datasets=tuple(complete), failed=error is not None, error_class=error)


def _items_value(settings):
    raw = (settings or {}).get(ITEMS_SETTING)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw


def _specs_from(raw):
    specs = []
    for entry in raw:
        if isinstance(entry, str) and entry.strip():
            item_id = entry.strip()
            specs.append({"item_id": item_id, "credential": token_name(item_id)})
            continue
        if not isinstance(entry, dict):
            continue
        item_id = entry.get("item_id")
        if not isinstance(item_id, str) or not item_id.strip():
            continue
        item_id = item_id.strip()
        credential = entry.get("credential")
        if not isinstance(credential, str) or not credential.strip():
            credential = token_name(item_id)
        specs.append({"item_id": item_id, "credential": credential.strip()})
    return specs


def _dedupe(specs):
    found, seen = [], set()
    for spec in specs:
        if spec["item_id"] in seen:
            continue
        seen.add(spec["item_id"])
        found.append(spec)
    return found


def _token_for(credentials, spec, *, sole):
    token = str((credentials or {}).get(spec["credential"]) or "").strip()
    if token:
        return token
    # One unmigrated item: the sealed legacy token still belongs to that item.
    if sole and spec["credential"] != LEGACY_TOKEN:
        return str((credentials or {}).get(LEGACY_TOKEN) or "").strip()
    return ""


def _failed_item(spec, error_class):
    item_id = spec.get("item_id") or "poll"
    scope = {"account": spec["item_id"]} if spec.get("item_id") else None
    return Record(ITEM_DATASET, item_id, state="failed", error_class=error_class, scope=scope)


def _poll_item(http, host, headers, token, expected_item_id):
    accounts = _call(http, host, "/accounts/get", headers, {"access_token": token})
    rows, item = accounts.get("accounts"), accounts.get("item") or {}
    if not isinstance(rows, list) or not isinstance(item, dict):
        raise PollError("invalid_response")
    item_id = item.get("item_id")
    if not isinstance(item_id, str) or not item_id:
        raise PollError("missing_scope")
    if expected_item_id is not None and item_id != expected_item_id:
        raise PollError("item_mismatch")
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
    return records, tuple(complete)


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
            raise status_error(response, error_class=code)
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
