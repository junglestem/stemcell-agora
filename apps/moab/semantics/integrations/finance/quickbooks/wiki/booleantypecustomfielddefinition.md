# booleantypecustomfielddefinition

The collector stages this data as `booleantypecustomfielddefinition`. A custom field definition for Boolean values. The collector queries this type through GET /v3/company/{realm}/query. See the `BooleanTypeCustomFieldDefinition` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks boolean type custom field definition
Synonyms: QBO boolean type custom field definition, Intuit BooleanTypeCustomFieldDefinition

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks boolean type custom field definition record key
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
