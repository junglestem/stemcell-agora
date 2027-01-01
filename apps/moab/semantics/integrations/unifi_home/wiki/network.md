# network

A configured network from the controller's network configuration.

Preferred label: Network
Synonyms: Network read

## Fields

### source_record

Collector-assigned key for the staged `rest_networkconf` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `rest_networkconf` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Name of the configured Network a client can belong to.

Preferred label: Network
Synonyms: network name

### purpose

Purpose string stored on the network configuration. The supplied console views do not show this configuration code.

Preferred label: Network Purpose Code
Synonyms: network role

### enabled

Boolean enabled flag reported for the configured network.

Preferred label: Enabled
Synonyms: enable flag

### vlan

VLAN number for the configured network. The projection reads the controller's numeric text as an integer.

Preferred label: VLAN
Synonyms: VLAN ID, network VLAN
