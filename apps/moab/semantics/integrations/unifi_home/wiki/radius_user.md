# radius_user

An account record from the controller's RADIUS account configuration.

Preferred label: RADIUS Account
Synonyms: RADIUS Account read

## Fields

### source_record

Collector-assigned key for the staged `rest_account` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `rest_account` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Account name in the controller's RADIUS configuration.

Preferred label: Name
Synonyms: display name

### vlan

VLAN number supplied on the RADIUS account record, when present.

Preferred label: VLAN
Synonyms: VLAN assignment
