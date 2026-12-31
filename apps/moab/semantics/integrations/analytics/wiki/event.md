# event

One event name with its occurrence and user counts for a property across its available reporting history.

Preferred label: Event traffic
Synonyms: Analytics events, tracked events
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The collector key joins property ID, event name, and row position.

Preferred label: Event record key
Synonyms: staged record key, row identifier

### property_id

The Google Analytics property identifier from the report request.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### name

The event name returned by GA4.

Preferred label: Event name
Synonyms: event identifier, tracked action name

### count

The number of occurrences reported by GA4.

Preferred label: Event count
Synonyms: event occurrences, occurrence count

### users

The number of distinct users reported for the event.

Preferred label: Total users
Synonyms: user count, distinct visitors
