# refundreceipt

The collector stages this data as `refundreceipt`. A receipt for a customer refund. The collector queries this type through GET /v3/company/{realm}/query. See the `RefundReceipt` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks refund receipt
Synonyms: QBO refund receipt, Intuit RefundReceipt

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks refund receipt record key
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
