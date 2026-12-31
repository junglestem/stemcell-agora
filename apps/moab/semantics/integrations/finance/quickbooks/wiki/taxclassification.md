# taxclassification

The collector stages this data as `taxclassification`. A grouping used in determining the applicable tax treatment of an item. The collector queries this type through GET /v3/company/{realm}/query. See the `TaxClassification` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks tax classification
Synonyms: QBO tax classification, Intuit TaxClassification

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks tax classification record key
Synonyms: collector key, staged identifier

### id

`Id` supplies this projection. Intuit object identifier in the company realm.

Preferred label: object identifier
Synonyms: QuickBooks id
Alignment: https://schema.org/identifier

### name

`Name` supplies the tax classification name.

Preferred label: tax classification name
Synonyms: classification name

### code

`Code` supplies the tax classification code.

Preferred label: tax classification code
Synonyms: classification code

### description

`Description` supplies the tax classification description.

Preferred label: tax classification description
Synonyms: classification description

### level

`Level` supplies the tax classification level.

Preferred label: tax classification level
Synonyms: classification level

### parent_name

`ParentRef.name` supplies the parent tax classification name.

Preferred label: parent tax classification name
Synonyms: parent classification name

### parent_id

`ParentRef.value` supplies the parent tax classification identifier.

Preferred label: parent tax classification identifier
Synonyms: parent classification ID
