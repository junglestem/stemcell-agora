# firewall_rule

A rule in the controller's firewall configuration.

Preferred label: Firewall Rule
Synonyms: Firewall Rule read

## Fields

### source_record

Collector-assigned key for the staged `rest_firewallrule` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `rest_firewallrule` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Configured name of the firewall rule.

Preferred label: Name
Synonyms: display name

### enabled

Boolean enabled flag reported for the firewall rule.

Preferred label: Enabled
Synonyms: enable flag

### action

Action token stored on the classic firewall rule.

Preferred label: Firewall Action
Synonyms: rule disposition
