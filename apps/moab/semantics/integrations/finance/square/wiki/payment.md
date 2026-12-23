# payment

The collector stages this data as `payments`. One object from the `payments` response array documented in `raw/payments.txt`. GET /v2/payments reads per location. The shared payment term is in `finance/terms/payment.md`. The amount is the payment amount before any separately recorded tip.

Preferred label: Square payment
Synonyms: Square tender payment, seller payment
Broader: business payment

## Fields

### source_record

The object’s Square `id` from the list or search result.

Preferred label: Square payment record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Vendor identifier of the payment.

Preferred label: payment identifier
Synonyms: Square payment id
Alignment: https://schema.org/identifier

### status

`status` supplies this projection. Current vendor lifecycle value from the payment object.

Preferred label: payment status
Synonyms: Square payment state

### location_id

`location_id` supplies this projection. Location identifier on the payload and staged site scope.

Preferred label: payment location identifier
Synonyms: selling location id
Alignment: https://schema.org/identifier

### created_at

`created_at` supplies this projection. Timestamp when Square created the payment.

Preferred label: payment creation time
Synonyms: creation timestamp

### amount_minor

`amount_money.amount` supplies this projection. Integer in currency minor units from `amount_money`.

Preferred label: payment amount in minor units
Synonyms: payment amount in smallest units
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### currency

`amount_money.currency` supplies this projection. Currency code paired with the projected amount.

Preferred label: payment currency
Synonyms: amount currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier
