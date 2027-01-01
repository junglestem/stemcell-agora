# authorization

An authorization window returned by the classic controller.

Preferred label: Guest Authorization Record
Synonyms: Guest Authorization Record read

## Fields

### source_record

Collector-assigned key for the staged `stat_authorization` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_authorization` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### start

Numeric timestamp on the controller record for when guest authorization starts. The supplied console views have no corresponding field.

Preferred label: Start Timestamp
Synonyms: guest authorization start

### end

Numeric timestamp on the controller record for when guest authorization expires. The supplied console views have no corresponding field.

Preferred label: End Timestamp
Synonyms: guest authorization end
