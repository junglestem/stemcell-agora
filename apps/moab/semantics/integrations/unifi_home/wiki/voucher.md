# voucher

A voucher returned by the classic controller.

Preferred label: Guest Voucher Record
Synonyms: Guest Voucher Record read

## Fields

### source_record

Collector-assigned key for the staged `stat_voucher` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_voucher` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### status

Status string staged on the classic controller's voucher record.

Preferred label: Voucher Status
Synonyms: voucher state

### duration

Numeric duration staged on the classic voucher record.

Preferred label: Voucher Duration
Synonyms: voucher validity interval
