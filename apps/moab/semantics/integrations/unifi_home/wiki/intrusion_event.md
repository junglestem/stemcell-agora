# intrusion_event

A record from the controller's intrusion detection event feed.

Preferred label: Intrusion Detection Event
Synonyms: Intrusion Detection Event read

## Fields

### source_record

Collector-assigned key for the staged `stat_ips_event` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_ips_event` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### key

Controller classification key staged on the intrusion event. The supplied console views have no corresponding field.

Preferred label: Intrusion Event Code
Synonyms: intrusion event key

### time

Numeric occurrence timestamp staged on the intrusion event record.

Preferred label: Intrusion Event Time
Synonyms: intrusion event timestamp
