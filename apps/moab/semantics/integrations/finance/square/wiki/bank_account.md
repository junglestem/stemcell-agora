# bank_account

The collector stages this data as `bank_accounts`. One object from the `bank_accounts` response array documented in `raw/bank-accounts.txt`. GET /v2/bank-accounts lists the seller account objects.

Preferred label: Square bank account
Synonyms: linked bank account, seller bank account
Alignment: https://spec.edmcouncil.org/fibo/ontology/FBC/ProductsAndServices/ClientsAndAccounts/Account

## Fields

### source_record

The object’s Square `id` from the list or search result.

Preferred label: Square bank account record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Square identifier of the bank account record.

Preferred label: bank account identifier
Synonyms: linked account id
Alignment: https://schema.org/identifier

### bank_name

`bank_name` supplies this projection. Name of the bank.

Preferred label: bank name
Synonyms: institution name
Alignment: https://schema.org/name

### account_type

`account_type` supplies this projection. Bank account type, such as checking or savings.

Preferred label: bank account type
Synonyms: deposit account kind

### currency

`currency` supplies this projection. Currency associated with this bank account.

Preferred label: bank account currency
Synonyms: account currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

### country

`country` supplies this projection. Country code of the bank account.

Preferred label: bank account country
Synonyms: bank country

### status

`status` supplies this projection. Square status of the bank account record.

Preferred label: bank account status
Synonyms: bank account state

### creditable

`creditable` supplies this projection. Whether Square reports the account can accept credits.

Preferred label: credit eligible
Synonyms: can receive credits

### debitable

`debitable` supplies this projection. Whether Square reports the account can accept debits.

Preferred label: debit eligible
Synonyms: can be debited
