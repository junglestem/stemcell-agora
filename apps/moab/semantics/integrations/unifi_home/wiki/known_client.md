# known_client

A client in the controller's historical client inventory.

Preferred label: Known Client Devices
Synonyms: Known Client Devices read

## Fields

### source_record

Collector-assigned key for the staged `stat_alluser` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_alluser` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Saved name in the controller's historical client inventory.

Preferred label: Name
Synonyms: display name

### hostname

Host name stored on the historical client record when supplied.

Preferred label: Hostname
Synonyms: host name

### first_seen

Numeric first-seen timestamp stored for this client in the classic controller inventory. The supplied Client Devices filter shows Last Seen.

Preferred label: First Seen Timestamp
Synonyms: first observation

### last_seen

Last Seen timestamp from the controller's historical client record. It gives the latest recorded observation of this client.

Preferred label: Last Seen
Synonyms: last observation
