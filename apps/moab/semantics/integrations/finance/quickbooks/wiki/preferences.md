# preferences

The collector stages this data as `preferences`. Company preferences returned by GET /v3/company/{realm}/preferences. See the `Preferences` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks preferences
Synonyms: QBO preferences, Intuit Preferences

## Fields

### source_record

The `Preferences.Id` converted to text when present, otherwise the requested realm id.

Preferred label: QuickBooks preferences record key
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
