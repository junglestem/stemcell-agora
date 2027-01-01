# firewall_group

A group in the controller's firewall configuration.

Preferred label: Firewall Group
Synonyms: Firewall Group read

## Fields

### source_record

Collector-assigned key for the staged `rest_firewallgroup` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `rest_firewallgroup` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Configured name of the firewall group.

Preferred label: Name
Synonyms: display name

### type

Group type token stored as group_type on the controller's firewall group record.

Preferred label: Firewall Group Type
Synonyms: group type code
