# port_forward_status

A rule returned by the controller's port forwarding status read.

Preferred label: Port Forwarding Status Entry
Synonyms: Port Forwarding Status Entry read

## Fields

### source_record

Collector-assigned key for the staged `stat_portforward` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_portforward` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Name reported for the rule by the port forwarding status read.

Preferred label: Name
Synonyms: display name

### enabled

Boolean enabled flag reported for the port forwarding rule in the status read.

Preferred label: Enabled
Synonyms: enable flag
