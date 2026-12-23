# location

The collector stages this data as `locations`. One object from the `locations` response array documented in `raw/locations.txt`. GET /v2/locations includes inactive locations.

Preferred label: Square location
Synonyms: seller location, Square site
Alignment: https://schema.org/Place

## Fields

### source_record

The object’s Square `id` from the list or search result.

Preferred label: Square location record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Vendor location identifier and staged site scope.

Preferred label: location identifier
Synonyms: Square location id
Alignment: https://schema.org/identifier

### name

`name` supplies this projection. Seller-assigned location name.

Preferred label: location name
Synonyms: store name
Alignment: https://schema.org/name

### status

`status` supplies this projection. Location status such as ACTIVE or INACTIVE.

Preferred label: location status
Synonyms: site status

### type

`type` supplies this projection. Vendor location type such as physical or mobile.

Preferred label: location type
Synonyms: site kind

### timezone

`timezone` supplies this projection. IANA time zone for the location.

Preferred label: location time zone
Synonyms: store time zone

### currency

`currency` supplies this projection. The currency used at the location.

Preferred label: location currency
Synonyms: store currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier

### country

`country` supplies this projection. Country code of the location.

Preferred label: location country
Synonyms: store country

### merchant_id

`merchant_id` supplies this projection. Identifier of the seller associated with the location.

Preferred label: merchant identifier
Synonyms: seller id
Alignment: https://schema.org/identifier
