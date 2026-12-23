# companyinfo

The collector stages this data as `companyinfo`. Company information returned by GET /v3/company/{realm}/companyinfo/{realm}. See the `CompanyInfo` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks company info
Synonyms: QBO company info, Intuit CompanyInfo
Alignment: https://schema.org/Organization

## Fields

### source_record

The `CompanyInfo.Id` converted to text when present, otherwise the requested realm id.

Preferred label: QuickBooks company info record key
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
