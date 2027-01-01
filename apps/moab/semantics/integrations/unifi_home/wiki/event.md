# event

An event recorded by the controller.

Preferred label: Controller Event
Synonyms: Controller Event read

## Fields

### source_record

Collector-assigned key for the staged `stat_event` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `stat_event` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### key

Controller classification key staged on the event. The supplied console views have no corresponding field.

Preferred label: Event Code
Synonyms: event key

### message

Message from the controller's msg field on the event record.

Preferred label: Event Message
Synonyms: event text

### time

Numeric occurrence timestamp staged on the event record.

Preferred label: Event Time
Synonyms: event timestamp
