# companycurrency

The collector stages this data as `companycurrency`. A currency used by the company and its properties. The collector queries this type through GET /v3/company/{realm}/query. See the `CompanyCurrency` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks company currency
Synonyms: QBO company currency, Intuit CompanyCurrency

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks company currency record key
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
