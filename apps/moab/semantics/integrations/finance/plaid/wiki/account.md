# account

One account at the Item's financial institution. The payload is one `AccountBase` from `accounts` in `raw/accounts-get.txt` (`POST /accounts/get`). The pinned text says Plaid returns active accounts that can carry a balance, and that the balance is the cached balance from the last successful Item update, not a live balance. FIBO's Account is a container for records of a business arrangement for regular transactions and services (https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Account). This row is aligned to that class. It does not restate the class.

Preferred label: Plaid account
Synonyms: linked account, institution account
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Account

## Fields

### source_record

The collector's record key: the `account_id`. The read catalog adds this key beside the payload. The row's account scope is the Item id, not this account id.

Preferred label: account record key
Synonyms: staged account key, account key

### account_id

Plaid's identifier for this account. Bottom-up, it is the payload field `account_id` in `raw/accounts-get.txt`. The pinned text says the value does not change unless Plaid cannot reconcile the account. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: account identifier
Synonyms: plaid account id, account code
Alignment: https://schema.org/identifier

### name

The account name assigned by the user or by the institution. Bottom-up, it is the payload field `name` in `raw/accounts-get.txt`. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: account name
Synonyms: display name, account label
Alignment: https://schema.org/name

### type

The account type Plaid last reported. Bottom-up, it is the payload field `type` in `raw/accounts-get.txt`. The pinned enum includes depository, credit, loan, investment, brokerage, payroll, and other. The pinned text says the value can change on a later refresh. This field cites no standard term.

Preferred label: account type
Synonyms: account kind, plaid type

### subtype

The finer account type Plaid last reported. Bottom-up, it is the payload field `subtype` in `raw/accounts-get.txt`. The pinned text says this value can change on a later refresh, the same way `type` can. This field cites no standard term.

Preferred label: account subtype
Synonyms: account detail, plaid subtype

### current

The total amount of funds in the account, or owed by it. Bottom-up, it is `balances.current` in `raw/accounts-get.txt`. The pinned text says a credit account uses a positive current balance for the amount owed. The read catalog projects that path as a decimal named `current`. FIBO's Balance is the amount of money available or owed (https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance). This value is aligned to that class.

Preferred label: current balance
Synonyms: ledger balance, present balance
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance

### available

The amount that can be withdrawn, as the institution reports it. Bottom-up, it is `balances.available` in `raw/accounts-get.txt`. The pinned text says that when an institution reports only one balance, Plaid may return that value as both available and current. The read catalog projects that path as a decimal named `available`. This value is the same FIBO Balance, the withdrawable amount rather than the total.

Preferred label: available balance
Synonyms: withdrawable balance, available funds
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance

### currency

The ISO 4217 currency code of the balance. Bottom-up, it is `balances.iso_currency_code` in `raw/accounts-get.txt`. The pinned text says this is null when `unofficial_currency_code` is set. The read catalog projects the ISO code as `currency`. FIBO's CurrencyIdentifier is the identifier of a currency (https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier). This code is aligned to that class.

Preferred label: currency code
Synonyms: ISO currency, balance currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

## Notes

The mask, the official name, and the unofficial currency code stay on the payload and are not projected. These amounts are the cached balances `/accounts/get` returns. The real-time amounts from `/accounts/balance/get` are the balance rows.
