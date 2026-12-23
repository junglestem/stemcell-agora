# purchase

The collector stages this data as `purchase`. A purchase transaction, such as an expense paid at the time of purchase. The collector queries this type through GET /v3/company/{realm}/query. See the `Purchase` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks purchase
Synonyms: QBO purchase, Intuit Purchase

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks purchase record key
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
