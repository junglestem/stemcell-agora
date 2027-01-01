# port_forward

A rule from the controller's port forwarding configuration.

Preferred label: Port Forwarding Rule
Synonyms: Port Forwarding Rule read

## Fields

### source_record

Collector-assigned key for the staged `rest_portforward` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `rest_portforward` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Configured name of the port forwarding rule.

Preferred label: Name
Synonyms: display name

### enabled

Boolean enabled flag reported for the port forwarding rule in the configuration.

Preferred label: Enabled
Synonyms: enable flag
