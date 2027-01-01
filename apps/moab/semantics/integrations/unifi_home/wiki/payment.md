# payment

A payment returned by the classic controller.

Preferred label: Hotspot Payment Record
Synonyms: Hotspot Payment Record read

## Fields

### source_record

Collector-assigned key for the staged `stat_payment` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_payment` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### status

Status string staged on the classic controller's hotspot payment record.

Preferred label: Hotspot Payment Status
Synonyms: hotspot payment state

### amount

Amount staged on the classic payment row. Read it with the currency on the same row.

Preferred label: Payment Amount
Synonyms: hotspot charge

### currency

Currency text staged on the classic hotspot payment row.

Preferred label: Payment Currency
Synonyms: charge currency
