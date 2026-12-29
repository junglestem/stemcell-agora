# logbook

`GET /api/logbook/<timestamp>` returns activity entries for the previous 24 hours. The collector stages each entry, including activity without an entity ID.

Preferred label: logbook entry
Synonyms: activity entry

## Fields

### source_record

A digest of the entry contents plus the occurrence number.

Preferred label: source record
Synonyms: activity record key

### entity_id

The associated entity ID, when the entry names one.

Preferred label: entity id
Synonyms: entity identifier

### name

The display name reported for the activity.

Preferred label: name
Synonyms: display name

### state

The associated state value, when present.

Preferred label: state
Synonyms: reported value

### message

The activity message, when present.

Preferred label: message
Synonyms: activity description

### when

When the logged activity took place.

Preferred label: when
Synonyms: activity time

### domain

The Home Assistant domain associated with the activity.

Preferred label: domain
Synonyms: integration domain
