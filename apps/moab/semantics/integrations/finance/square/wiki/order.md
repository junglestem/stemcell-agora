# order

The collector stages this data as `orders`. One object from the `orders` response array documented in `raw/orders-search.txt`. POST /v2/orders/search reads by location groups. The total includes the effects of discounts and taxes as calculated by Square.

Preferred label: Square order
Synonyms: sales order, Square sale
Alignment: https://schema.org/Order

## Fields

### source_record

The object’s Square `id` from the list or search result.

Preferred label: Square order record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Vendor identifier of the order.

Preferred label: order identifier
Synonyms: Square order id
Alignment: https://schema.org/identifier

### state

`state` supplies this projection. Current vendor lifecycle value from the order object.

Preferred label: order state
Synonyms: Square order state

### location_id

`location_id` supplies this projection. Location identifier on the payload and staged site scope.

Preferred label: order location identifier
Synonyms: selling location id
Alignment: https://schema.org/identifier

### created_at

`created_at` supplies this projection. Timestamp when Square created the order.

Preferred label: order creation time
Synonyms: creation timestamp

### total_minor

`total_money.amount` supplies this projection. Integer in currency minor units from `total_money`.

Preferred label: order total in minor units
Synonyms: order total in smallest units
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### currency

`total_money.currency` supplies this projection. Currency code paired with the projected amount.

Preferred label: order currency
Synonyms: amount currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier
