# history

`GET /api/history/period/<timestamp>` returns state observations grouped by entity. The collector requests the last 24 hours for every entity listed by `/api/states` and stages each returned observation with its attributes.

Preferred label: entity history observation
Synonyms: past state reading

## Fields

### source_record

A digest of the observation contents plus the occurrence number.

Preferred label: source record
Synonyms: history record key

### entity_id

The entity that reported the state.

Preferred label: entity id
Synonyms: entity identifier

### state

The value reported in this observation.

Preferred label: state
Synonyms: historical value

### last_changed

The time the state last changed.

Preferred label: last changed
Synonyms: change timestamp

### last_updated

The time the state or its attributes were last updated.

Preferred label: last updated
Synonyms: update timestamp

### name

The entity's friendly name from `attributes.friendly_name`, when present.

Preferred label: name
Synonyms: friendly name
