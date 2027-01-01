# guest

A guest record returned by the classic controller.

Preferred label: Guest Client
Synonyms: Guest Client read

## Fields

### source_record

Collector-assigned key for the staged `stat_guest` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_guest` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Name supplied on the guest record when present.

Preferred label: Name
Synonyms: display name

### hostname

Host name stored on the guest record when supplied.

Preferred label: Hostname
Synonyms: host name

### start

Numeric timestamp on the controller record for when guest access starts. The supplied console views have no corresponding field.

Preferred label: Start Timestamp
Synonyms: guest access start

### end

Numeric timestamp on the controller record for when guest access expires. The supplied console views have no corresponding field.

Preferred label: End Timestamp
Synonyms: guest access end
