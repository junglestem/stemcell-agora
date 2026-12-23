# Plaid

Staged Plaid items, accounts, and transactions for the sandbox access token the collector holds. The collector sends `Plaid-Version: 2020-09-14` and calls only `https://sandbox.plaid.com`. The calls are `POST /accounts/get` and `POST /transactions/sync`. It never calls `/accounts/balance/get`.

This pack's Mecro home is finance. The finance lexicon is declared empty, and this folder defines no shared finance term. QuickBooks and Square are not in this batch. A Plaid account is cited to FIBO's Account, and a Plaid transaction is cited to FIBO's IndividualTransaction. Those are borrowed alignments, not local copies of the ontologies.

Every row's account scope is the `item_id` verified by `/accounts/get`. A transaction is staged only when its `account_id` is one of that item's accounts. Each poll syncs from an empty cursor. A stored cursor is not read and not written. Added and modified rows are kept. A removed row drops that transaction from the set.

Preferred label: Plaid
Synonyms: linked accounts, bank link

## Outside the read catalog

An item payload also carries the webhook, product lists, and the institution name. An account payload also carries the mask, the official name, and the verification fields. A transaction payload also carries merchant, category, and location fields. Those stay on the payload and are not projected.

If an item payload echoes `access_token`, that key is redacted to a presence marker. The collector's own token is not written into the row.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the matching extract under `raw/`, and the read catalog. Top-down, finance entities cite FIBO core classes, and identifier fields cite Schema.org. The emitter records a FIBO Alignment URL under the FIBO vendor name and a Schema.org Alignment URL under the Schema.org vendor name. These pages are drafts. Nothing here certifies an ontology version.
