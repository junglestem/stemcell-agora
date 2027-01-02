# Plaid

Staged Plaid items, accounts, real-time balances, transactions, removed transactions, liabilities, and liability APRs for the access token the collector holds. The collector sends `Plaid-Version: 2020-09-14` and calls `https://sandbox.plaid.com` or `https://production.plaid.com`, whichever `PLAID_ENVIRONMENT` names. The calls are `POST /accounts/get`, `POST /accounts/balance/get`, `POST /liabilities/get`, and `POST /transactions/sync`.

This pack's Mecro home is finance. The runtime finance lexicon is declared empty. Shared finance terms live under the Mecro folder’s `terms/` directory. A Plaid account is cited to FIBO's Account, and a Plaid transaction is cited to FIBO's IndividualTransaction. Those are borrowed alignments, not local copies of the ontologies.

Every row's account scope is the `item_id` verified by `/accounts/get`. A transaction is staged for every account the sync returns, including an `account_id` that `/accounts/get` did not list. Each poll syncs from an empty cursor. A stored cursor is not read and not written. Added and modified rows fold into the current transactions. A transaction that is still in `removed` at the end of the sync is staged as `removed_transaction` and is not kept in the current set. `/accounts/balance/get` stages real-time balances. `/liabilities/get` stages each liability object and each APR. An unavailable product or `PRODUCT_NOT_READY` without `Retry-After` yields no rows from that read. The collector asks again on its ordinary cadence.

Preferred label: Plaid
Synonyms: linked accounts, bank link

## Outside the read catalog

An item payload also carries the webhook, product lists, and the institution name. An account or balance payload also carries the mask, the official name, and the verification fields. A transaction payload also carries merchant, category, and location fields. A liability payload also carries the account number, origination terms, and the APR array. Those stay on the payload and are not projected, except that each APR object is also its own `liability_apr` row.

If an item payload echoes `access_token`, that key is redacted to a presence marker. The collector's own token is not written into the row.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the matching extract under `raw/`, and the read catalog. Top-down, finance entities cite FIBO core classes, and identifier fields cite Schema.org. The emitter records a FIBO Alignment URL under the FIBO vendor name and a Schema.org Alignment URL under the Schema.org vendor name. These pages are drafts. Nothing here certifies an ontology version.
