# bill

The collector stages this data as `bill`. An amount owed to a supplier. The collector queries this type through GET /v3/company/{realm}/query. See the `Bill` element in `raw/IntuitRestServiceDef.xsd.txt`.

Preferred label: QuickBooks bill
Synonyms: QBO bill, Intuit Bill

## Fields

### source_record

The Intuit object `Id` converted to text.

Preferred label: QuickBooks bill record key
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

### due_date

`DueDate` supplies this projection. Date payment is due on the bill.

Preferred label: bill due date
Synonyms: payment deadline
Alignment: https://schema.org/paymentDueDate

### balance

`Balance` supplies this projection. Remaining amount owed on the bill.

Preferred label: bill balance
Synonyms: unpaid amount
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### total

`TotalAmt` supplies this projection. Total bill amount.

Preferred label: bill total
Synonyms: billed total
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### aging_bucket

The read model derives this field at query time from `DueDate` and `Balance`. When balance is positive and a due date is present, the value is `Current` while not yet due, otherwise `1–30`, `31–60`, `61–90`, or `91+` by days past due. Rows without an outstanding balance leave the field empty.

Preferred label: bill aging bucket
Synonyms: days past due band, AP aging
