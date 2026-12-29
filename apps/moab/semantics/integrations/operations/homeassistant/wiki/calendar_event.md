# calendar_event

`GET /api/calendars/<entity_id>` returns events for one calendar. The collector requests the next 24 hours and adds the calendar entity ID to each event.

Preferred label: calendar event
Synonyms: calendar appointment

## Fields

### source_record

A digest of the staged event contents plus the occurrence number.

Preferred label: source record
Synonyms: calendar event key

### calendar_entity_id

The calendar entity ID from the request path.

Preferred label: calendar entity id
Synonyms: parent calendar ID

### summary

The event summary.

Preferred label: summary
Synonyms: event title

### start_at

The timestamp for a timed event, read from `start.dateTime`.

Preferred label: start at
Synonyms: start timestamp

### end_at

The end timestamp for a timed event, read from `end.dateTime`.

Preferred label: end at
Synonyms: end timestamp

### start_date

The start date for an all-day event, read from `start.date`.

Preferred label: start date
Synonyms: all-day start

### end_date

The end date for an all-day event, read from `end.date`.

Preferred label: end date
Synonyms: all-day end
