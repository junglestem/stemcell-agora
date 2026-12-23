# payment

The collector stages this data as `payment`. One `Payment` returned by the company query. See `raw/Finance.xsd.txt` for the type and `finance/terms/payment.md` for the shared meaning. The projection contains the total and omits invoice allocations.

Preferred label: QuickBooks payment
Synonyms: customer receipt, QBO payment
Broader: business payment

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks payment record key
Synonyms: collector key, staged identifier

### id

`Id` supplies this projection. Intuit object identifier in the company realm.

Preferred label: object identifier
Synonyms: QuickBooks id
Alignment: https://schema.org/identifier

### date

`TxnDate` supplies this projection. Accounting transaction date of the payment.

Preferred label: payment transaction date
Synonyms: receipt date
Alignment: https://purl.org/dc/terms/date

### customer

`CustomerRef.name` supplies this projection. Display name on the customer reference, when present. The shared term is in `finance/terms/customer.md`.

Preferred label: referenced customer name
Synonyms: customer display name
Alignment: https://schema.org/name

### total

`TotalAmt` supplies this projection. Payment total as an Intuit decimal amount.

Preferred label: payment total
Synonyms: received amount
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### currency

`CurrencyRef.value` supplies this projection. Currency code from the object currency reference, when present.

Preferred label: bookkeeping currency
Synonyms: currency code
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier
