# payout

The collector stages this data as `payouts`. One object from the `payouts` response array documented in `raw/payouts.txt`. GET /v2/payouts reads per location. The amount is the payout to the destination reported by Square.

Preferred label: Square payout
Synonyms: seller disbursement, Square transfer

## Fields

### source_record

The object’s Square `id` from the list or search result.

Preferred label: Square payout record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Vendor identifier of the payout.

Preferred label: payout identifier
Synonyms: Square payout id
Alignment: https://schema.org/identifier

### status

`status` supplies this projection. Current vendor lifecycle value from the payout object.

Preferred label: payout status
Synonyms: Square payout state

### location_id

`location_id` supplies this projection. Location identifier on the payload and staged site scope.

Preferred label: payout location identifier
Synonyms: selling location id
Alignment: https://schema.org/identifier

### arrival_date

`arrival_date` supplies this projection. Expected arrival date of the payout at its destination.

Preferred label: payout arrival date
Synonyms: expected deposit date

### amount_minor

`amount_money.amount` supplies this projection. Integer in currency minor units from `amount_money`.

Preferred label: payout amount in minor units
Synonyms: payout amount in smallest units
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount

### currency

`amount_money.currency` supplies this projection. Currency code paired with the projected amount.

Preferred label: payout currency
Synonyms: amount currency
Alignment: https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/CurrencyIdentifier
