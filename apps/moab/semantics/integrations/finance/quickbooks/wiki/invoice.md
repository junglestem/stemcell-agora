# invoice

The collector stages this data as `invoice`. One `Invoice` returned by the company query. See the Invoice type in `raw/Finance.xsd.txt`. Numeric amounts are bookkeeping decimals, in the currency of the object when supplied.

Preferred label: QuickBooks invoice
Synonyms: sales invoice, QBO invoice
Alignment: https://schema.org/Invoice

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks invoice record key
Synonyms: collector key, staged identifier

### id

`Id` supplies this projection. Intuit object identifier in the company realm.

Preferred label: object identifier
Synonyms: QuickBooks id
Alignment: https://schema.org/identifier

### number

`DocNumber` supplies this projection. Intuit document number shown on the invoice.

Preferred label: invoice number
Synonyms: document number
Alignment: https://schema.org/identifier

### date

`TxnDate` supplies this projection. Transaction date on the invoice.

Preferred label: invoice transaction date
Synonyms: invoice date
Alignment: https://purl.org/dc/terms/date

### due_date

`DueDate` supplies this projection. Date payment is due on the invoice.

Preferred label: invoice due date
Synonyms: payment deadline
Alignment: https://schema.org/paymentDueDate

### customer

`CustomerRef.name` supplies this projection. Display name on the customer reference, when present. The shared term is in `finance/terms/customer.md`.

Preferred label: referenced customer name
Synonyms: customer display name
Alignment: https://schema.org/name

### total

`TotalAmt` supplies this projection. Total invoice amount.

Preferred label: invoice total
Synonyms: billed total
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### balance

`Balance` supplies this projection. Remaining amount due on the invoice.

Preferred label: invoice balance
Synonyms: unpaid amount
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### currency

`CurrencyRef.value` supplies this projection. Currency code from the object currency reference, when present.

Preferred label: bookkeeping currency
Synonyms: currency code
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

### aging_bucket

The read model derives this field at query time from `DueDate` and `Balance`. When balance is positive and a due date is present, the value is `Current` while not yet due, otherwise `1–30`, `31–60`, `61–90`, or `91+` by days past due. Rows without an outstanding balance leave the field empty.

Preferred label: invoice aging bucket
Synonyms: days past due band, AR aging
