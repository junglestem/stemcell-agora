# account

The collector stages this data as `account`. One `Account` from the all-status company query, sorted by Name. See `raw/Finance.xsd.txt`. This is a ledger classification within the realm. The vendor reference does not establish record identity with a Plaid account or Square bank account.

Preferred label: QuickBooks ledger account
Synonyms: chart of accounts entry, bookkeeping account

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks ledger account record key
Synonyms: collector key, staged identifier

### id

`Id` supplies this projection. Intuit object identifier in the company realm.

Preferred label: object identifier
Synonyms: QuickBooks id
Alignment: https://schema.org/identifier

### name

`Name` supplies this projection. Display name in the chart of accounts.

Preferred label: ledger account name
Synonyms: account display name
Alignment: https://schema.org/name

### type

`AccountType` supplies this projection. Vendor classification such as Bank or Income.

Preferred label: ledger account type
Synonyms: bookkeeping account kind

### active

`Active` supplies this projection. Whether the account is active. The list includes inactive rows.

Preferred label: ledger account active flag
Synonyms: account active

### balance

`CurrentBalance` supplies this projection. Current balance Intuit reports for this account.

Preferred label: ledger account balance
Synonyms: current ledger balance
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Balance

### currency

`CurrencyRef.value` supplies this projection. Currency code from the object currency reference, when present.

Preferred label: bookkeeping currency
Synonyms: currency code
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier
