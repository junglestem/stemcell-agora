# salesreceipt

The collector stages this data as `salesreceipt`. A sales transaction for a purchase paid at the time of sale. The collector queries this type through GET /v3/company/{realm}/query. See the `SalesReceipt` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks sales receipt
Synonyms: QBO sales receipt, Intuit SalesReceipt

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks sales receipt record key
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
