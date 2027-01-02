# balance

One account balance refreshed by `POST /accounts/balance/get`. The payload is one `AccountBase` from `accounts` in `raw/balance-get.txt`. The pinned text says this call forces `available` and `current` to refresh instead of returning the cached balance from `/accounts/get`. FIBO's Balance is the amount of money available or owed (https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance). This row is aligned to that class. It does not restate the class.

Preferred label: Plaid balance
Synonyms: real-time balance, live balance
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance

## Fields

### source_record

The collector's record key: the `account_id`. The read catalog adds this key beside the payload. The row's account scope is the Item id, not this account id.

Preferred label: balance record key
Synonyms: staged balance key, balance key

### account_id

Plaid's identifier for this account. Bottom-up, it is the payload field `account_id` in `raw/balance-get.txt`. The pinned text says the value does not change unless Plaid cannot reconcile the account. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: account identifier
Synonyms: plaid account id, account code
Alignment: https://schema.org/identifier

### name

The account name assigned by the user or by the institution. Bottom-up, it is the payload field `name` in `raw/balance-get.txt`. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: account name
Synonyms: display name, account label
Alignment: https://schema.org/name

### type

The account type Plaid last reported. Bottom-up, it is the payload field `type` in `raw/balance-get.txt`. The pinned enum includes depository, credit, loan, investment, brokerage, payroll, and other. This field cites no standard term.

Preferred label: account type
Synonyms: account kind, plaid type

### subtype

The finer account type Plaid last reported. Bottom-up, it is the payload field `subtype` in `raw/balance-get.txt`. This field cites no standard term.

Preferred label: account subtype
Synonyms: account detail, plaid subtype

### current

The total amount of funds in the account, or owed by it, after the real-time refresh. Bottom-up, it is `balances.current` in `raw/balance-get.txt`. The pinned text says that when this call returns the field it may be null, and that a credit account uses a positive current balance for the amount owed. The read catalog projects that path as a decimal named `current`. This value is aligned to FIBO's Balance.

Preferred label: current balance
Synonyms: ledger balance, present balance
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance

### signed_balance

The per-account contribution to net cash position for Plaid and Plaid Demo. The read model keeps `balances.current` for depository and investment accounts and reverses its sign for credit and loan accounts. A negative credit balance therefore contributes positively. Other account types and missing or invalid current balances have no signed balance. Sum this field across matching balance records in one KPI, keeping currencies separate.

Preferred label: signed current balance
Synonyms: net cash position contribution

### available

The amount that can be withdrawn, as the institution reports it on the real-time refresh. Bottom-up, it is `balances.available` in `raw/balance-get.txt`. The pinned text says this is the value to use when a real-time balance is required. The read catalog projects that path as a decimal named `available`. This value is the same FIBO Balance, the withdrawable amount rather than the total.

Preferred label: available balance
Synonyms: withdrawable balance, available funds
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance

### limit

The credit limit, or the pre-arranged overdraft limit, reported with the real-time balance. Bottom-up, it is `balances.limit` in `raw/balance-get.txt`. The pinned text says a credit account uses this for the credit limit and a depository account may use it for an overdraft limit. The read catalog projects that path as a decimal named `limit`. This value is the same FIBO Balance, the limit rather than the amount in the account.

Preferred label: balance limit
Synonyms: credit limit, overdraft limit
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance

### currency

The ISO 4217 currency code of the balance. Bottom-up, it is `balances.iso_currency_code` in `raw/balance-get.txt`. The pinned text says this is null when `unofficial_currency_code` is set. The read catalog projects the ISO code as `currency`. FIBO's CurrencyIdentifier is the identifier of a currency (https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier). This code is aligned to that class.

Preferred label: currency code
Synonyms: ISO currency, balance currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

## Notes

Plaid returns `balances.last_updated_datetime` only for Apple Card (`ins_136439`), as documented in `raw/balance-get.txt`. The balance read model does not project that field. Capture time governs the balance snapshot.

The mask, the official name, and the unofficial currency code stay on the payload and are not projected. The cached balance from `/accounts/get` stays on the account row. A refusal from this call, including `ITEM_LOGIN_REQUIRED`, is one failed balance row. The accounts, transactions, and liabilities from the same poll still stage.
