# port_forward_list

A rule returned by the controller's port forwarding list.

Preferred label: Port Forwarding List Entry
Synonyms: Port Forwarding List Entry read

## Fields

### source_record

Collector-assigned key for the staged `list_portforward` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `list_portforward` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Name reported for the rule by the port forwarding list.

Preferred label: Name
Synonyms: display name

### enabled

Boolean enabled flag reported for the port forwarding rule in the list.

Preferred label: Enabled
Synonyms: enable flag
