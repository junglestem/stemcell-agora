# profit_line

The read model derives one row per posting line on staged profit documents at query time. It does not stage a collector dataset of this name. Invoice, sales receipt, credit memo and refund receipt lines resolve the item's income account. Bill, purchase, vendor credit and journal entry lines resolve the line's account. Credits and refunds reverse document direction. Journal lines apply debit and credit against the account's normal balance. Payments and bill payments settle balances and contribute no rows. See the schema notes on QuickBooks for the signed-amount rule.

Preferred label: QuickBooks profit line
Synonyms: signed P&L line, net profit fact

## Fields

### source_record

The posting document's collector record key with the zero-based line index, as `{document_id}:{line_index}`.

Preferred label: profit line record key
Synonyms: derived line key, signed line identifier

### document

The posting document dataset name that supplied the line, such as `invoice` or `bill`.

Preferred label: source document kind
Synonyms: posting document type, QBO document dataset

### date

`TxnDate` on the posting document supplies this projection. Transaction date of the parent document.

Preferred label: profit line transaction date
Synonyms: posting date, document date
Alignment: https://purl.org/dc/terms/date

### account_type

The resolved QuickBooks `AccountType` for the line's income or expense account after catalog-declared reference lookups. Missing or conflicting references leave this empty.

Preferred label: ledger account type
Synonyms: bookkeeping account kind, P&L account class

### amount

`Amount` on the document line supplies this projection. Absolute line amount before sign convention.

Preferred label: profit line amount
Synonyms: line amount, unsigned amount
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### signed_amount

The read model derives this field at query time from `account_type`, line amount, document direction and journal posting type. Income and Other Income are positive. Expense, Cost of Goods Sold and Other Expense are negative. Credits and refunds reverse that sign. Journal debits reduce income and increase expense; credits do the reverse. Other or unresolved accounts leave this empty.

Preferred label: signed profit amount
Synonyms: P&L signed amount, net contribution
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### currency

`CurrencyRef.value` on the posting document supplies this projection. Currency code from the document currency reference, when present.

Preferred label: bookkeeping currency
Synonyms: currency code
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

### description

The read model composes this field at query time. The line's `Description` supplies it. When that text is empty, the document's `PrivateNote` supplies it. When both are empty, the field is empty.

Preferred label: profit line description
Synonyms: line memo, posting note
Alignment: https://schema.org/description
