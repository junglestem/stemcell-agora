# event

One event name with its occurrence and user counts for a property across its available reporting history.

Preferred label: Event traffic
Synonyms: Analytics events, tracked events
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The collector key joins property ID, event name, and row position. It has no column in the supplied GA4 reports.

Preferred label: Event record key
Synonyms: staged record key, row identifier

### property_id

The numeric GA4 property ID from the report request, staged as text. This is collector context with no column in the supplied reports.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### name

The event name returned by GA4.

Preferred label: Event name
Synonyms: event identifier, tracked action name

### count

Event count is the number of times GA4 recorded this event, staged as the integer `metrics.eventCount`.

Preferred label: Event count
Synonyms: event occurrences, occurrence count

### users

Total users counts distinct users for this event, staged as the integer `metrics.totalUsers`. The supplied reports display the separate Active users metric.

Preferred label: Total users
Synonyms: user count, distinct visitors
