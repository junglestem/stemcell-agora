# transaction

One Plaid transaction kept from a sync. The payload is one `Transaction` from `added` or `modified` in `raw/transactions-sync.txt` (`POST /transactions/sync`). The collector starts each poll with an empty cursor and keeps the latest added or modified object for each `transaction_id` that is still present at the end of the sync. A transaction that is still in `removed` is staged as `removed_transaction` instead. A transaction is staged even when its `account_id` was not in `/accounts/get`. FIBO's IndividualTransaction is an event with a monetary impact documented in the records of an account (https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/IndividualTransaction). This row is aligned to that class. It does not restate the class.

Preferred label: Plaid transaction
Synonyms: bank transaction, account activity
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/IndividualTransaction

## Fields

### source_record

The collector's record key: the `transaction_id`. The read catalog adds this key beside the payload. The row's account scope is the Item id.

Preferred label: transaction record key
Synonyms: staged transaction key, transaction key

### transaction_id

Plaid's identifier for this transaction. Bottom-up, it is the payload field `transaction_id` in `raw/transactions-sync.txt`. The pinned text says the id is case-sensitive. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: transaction identifier
Synonyms: plaid transaction id, transaction code
Alignment: https://schema.org/identifier

### account_id

The account associated with this transaction. Bottom-up, it is the payload field `account_id` in `raw/transactions-sync.txt`, the id of the account in which the pinned text says the transaction occurred. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: associated account identifier
Synonyms: transaction account id, account reference
Alignment: https://schema.org/identifier

### name

The merchant name or the transaction description. Bottom-up, it is the payload field `name` in `raw/transactions-sync.txt`. The pinned text calls this a legacy field and points at `merchant_name` for the merchant. The read catalog projects `name`, not `merchant_name`. This field cites no standard term.

Preferred label: transaction name
Synonyms: transaction description, payee text

### date

The transaction date. Bottom-up, it is the payload field `date` in `raw/transactions-sync.txt`. The pinned text says a pending transaction uses the day it occurred and a posted transaction uses the day it posted, both as `YYYY-MM-DD`. This field cites no standard term.

Preferred label: transaction date
Synonyms: activity date

### amount

The reported transaction amount in the transaction currency. Bottom-up, it is the payload field `amount` in `raw/transactions-sync.txt`, a number. The collector stages added and modified transactions that are still present at the end of the sync, including an account `/accounts/get` did not list, and does not filter on `pending`, so a pending row keeps the amount Plaid reported. The pinned text says that, except for Income, a positive amount means money moved out of the account, and that a pending amount can change before settlement. The read catalog projects it as a decimal. FIBO's MonetaryAmount is an amount of money in monetary units (https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount). This number is aligned to that class.

Preferred label: transaction amount
Synonyms: reported amount, money amount
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### pending

Whether the transaction is still pending. Bottom-up, it is the payload field `pending` in `raw/transactions-sync.txt`, true or false. The pinned text says pending details may change before settlement, and that not every institution provides pending transactions. This field cites no standard term.

Preferred label: pending transaction
Synonyms: unsettled flag, not posted

### currency

The ISO 4217 currency code of the amount. Bottom-up, it is the payload field `iso_currency_code` in `raw/transactions-sync.txt`. The pinned text says this is null when `unofficial_currency_code` is set. The read catalog projects the ISO code as `currency`. FIBO's CurrencyIdentifier is the identifier of a currency (https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier). This code is aligned to that class.

Preferred label: transaction currency
Synonyms: ISO currency, amount currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

## Notes

Merchant, category, location, and the unofficial currency code stay on the payload and are not projected. A sync that reports a mutation during pagination restarts from an empty cursor, up to three times, and then fails the poll.
