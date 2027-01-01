# alarm

An alarm returned in the controller's alarm list.

Preferred label: Controller Alarm
Synonyms: Controller Alarm read

## Fields

### source_record

Collector-assigned key for the staged `list_alarm` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `list_alarm` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### key

Controller classification key staged on the alarm. The supplied console views have no corresponding field.

Preferred label: Alarm Code
Synonyms: alarm key

### message

Message from the controller's msg field on the alarm record.

Preferred label: Alarm Message
Synonyms: alarm text

### time

Numeric occurrence timestamp staged on the alarm record.

Preferred label: Alarm Time
Synonyms: alarm timestamp

### archived

Whether the controller marks the alarm as archived.

Preferred label: Archived
Synonyms: archive flag
