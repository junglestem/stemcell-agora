# customer

The collector stages this data as `customers`. One object from the `customers` response array documented in `raw/customers.txt`. POST /v2/customers/search with no query lists profiles under the seller. The shared customer term is in `finance/terms/customer.md`. The profile can carry personal names or a company name.

Preferred label: Square customer
Synonyms: Square customer profile, buyer record
Broader: customer profile

## Fields

### source_record

The object’s Square `id` from the list or search result.

Preferred label: Square customer record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Square profile identifier.

Preferred label: customer identifier
Synonyms: profile id
Alignment: https://schema.org/identifier

### given_name

`given_name` supplies this projection. Given name on the profile.

Preferred label: customer given name
Synonyms: first name
Alignment: https://schema.org/givenName

### family_name

`family_name` supplies this projection. Family name on the profile.

Preferred label: customer family name
Synonyms: last name
Alignment: https://schema.org/familyName

### company_name

`company_name` supplies this projection. Company name on the profile.

Preferred label: customer company name
Synonyms: business name
Alignment: https://schema.org/name

### created_at

`created_at` supplies this projection. When Square created the customer profile.

Preferred label: customer creation time
Synonyms: profile creation timestamp

### updated_at

`updated_at` supplies this projection. When Square last updated the profile.

Preferred label: customer update time
Synonyms: profile modification timestamp
