# term

The collector stages this data as `term`. A sales or payment term defining when a balance falls due. The collector queries this type through GET /v3/company/{realm}/query. See the `Term` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks term
Synonyms: QBO term, Intuit Term

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks term record key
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
