# removed_transaction

One transaction Plaid reported in the `removed` array of `POST /transactions/sync`. The payload is one `RemovedTransaction` from `raw/transactions-sync.txt`. The pinned text says the array is transactions removed from the Item since the cursor, ordered by ascending last modified time. The collector starts each poll with an empty cursor, folds the pages, and stages the transactions that are still removed at the end of that sync. A transaction that is removed and later added again in the same sync stays in the transaction rows and is not staged here. No FIBO class is this removal notice. The transaction it names is the IndividualTransaction cited on the transaction page.

Preferred label: removed Plaid transaction
Synonyms: deleted transaction, dropped transaction

## Fields

### source_record

The collector's record key: the `transaction_id`. The read catalog adds this key beside the payload. The row's account scope is the Item id.

Preferred label: removed transaction record key
Synonyms: staged removal key, removal key

### transaction_id

Plaid's identifier for the removed transaction. Bottom-up, it is the payload field `transaction_id` in `raw/transactions-sync.txt`. The pinned text says the id is the removed transaction's id and that it is case-sensitive. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: transaction identifier
Synonyms: plaid transaction id, transaction code
Alignment: https://schema.org/identifier

### account_id

The account the removed transaction belonged to. Bottom-up, it is the payload field `account_id` in `raw/transactions-sync.txt`. The pinned text says this is the account of the removed transaction. The collector stages the row even when that account was not in `/accounts/get`. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: associated account identifier
Synonyms: transaction account id, account reference
Alignment: https://schema.org/identifier

## Notes

The removal is this object. The transaction row for the same id is not staged on that poll, and a finished sync retires a previously staged transaction that is no longer in the current set. Amount, name, and date are not on a `RemovedTransaction`.
