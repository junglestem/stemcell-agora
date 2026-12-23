# subscription

The collector stages this data as `subscriptions`. One object from the `subscriptions` response array documented in `raw/subscriptions-search.txt`. POST /v2/subscriptions/search reads the seller list with an empty initial request. The payload must identify a location.

Preferred label: Square subscription
Synonyms: seller subscription, recurring plan enrollment

## Fields

### source_record

The object’s Square `id` from the list or search result.

Preferred label: Square subscription record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Vendor subscription identifier.

Preferred label: subscription identifier
Synonyms: Square subscription id
Alignment: https://schema.org/identifier

### status

`status` supplies this projection. Square lifecycle value for the subscription.

Preferred label: subscription status
Synonyms: subscription state

### location_id

`location_id` supplies this projection. Location identifier from the payload and staged site scope.

Preferred label: subscription location identifier
Synonyms: subscription site id
Alignment: https://schema.org/identifier

### start_date

`start_date` supplies this projection. Date the subscription starts.

Preferred label: subscription start date
Synonyms: enrollment start
