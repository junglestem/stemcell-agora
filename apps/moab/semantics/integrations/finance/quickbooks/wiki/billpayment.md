# billpayment

The collector stages this data as `billpayment`. A payment of a supplier bill. See the shared term in `finance/terms/payment.md`. The collector queries this type through GET /v3/company/{realm}/query. See the `BillPayment` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks bill payment
Synonyms: QBO bill payment, Intuit BillPayment
Broader: business payment

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks bill payment record key
Synonyms: collector key, staged identifier

### id

`Id` supplies this projection. Intuit object identifier in the company realm.

Preferred label: object identifier
Synonyms: QuickBooks id
Alignment: https://schema.org/identifier

### updated

`MetaData.LastUpdatedTime` supplies this projection. Latest modification timestamp from Intuit metadata when present.

Preferred label: last modified time
Synonyms: last update timestamp
Alignment: https://purl.org/dc/terms/modified
