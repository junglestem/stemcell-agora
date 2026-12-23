# creditcardpaymenttxn

The collector stages this data as `creditcardpaymenttxn`. A payment recorded against a credit card balance. The collector queries this type through GET /v3/company/{realm}/query. See the `CreditCardPaymentTxn` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks credit card payment txn
Synonyms: QBO credit card payment txn, Intuit CreditCardPaymentTxn

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks credit card payment txn record key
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
