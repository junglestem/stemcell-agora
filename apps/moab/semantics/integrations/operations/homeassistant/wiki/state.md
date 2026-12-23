# state

One Home Assistant entity state. The collector stages every object in the array from `raw/get-states.txt` (`GET /api/states`). The pinned page says each object has `entity_id`, `state`, `last_changed`, and `attributes`. Top-down, a state with a value and a unit is a schema.org PropertyValue (https://schema.org/PropertyValue). The device registry is not staged. One physical device can appear as several of these rows.

Preferred label: entity state
Synonyms: entity reading, current reading
Alignment: https://schema.org/PropertyValue

## Fields

### source_record

The collector's record key: the `entity_id` when the object has one, otherwise the index in the list. The read catalog adds this key beside the payload.

Preferred label: entity record key
Synonyms: staged entity key, state key

### entity_id

The entity this row describes. Bottom-up, it is the payload field `entity_id` in `raw/get-states.txt`. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: entity identifier
Synonyms: entity id, object id
Alignment: https://schema.org/identifier

### state

The entity's current value, as text. Bottom-up, it is the payload field `state` in `raw/get-states.txt`. Top-down, that text is the schema.org value (https://schema.org/value).

Preferred label: state value
Synonyms: current value, reported value
Alignment: https://schema.org/value

### name

The friendly name, when the attributes carry one. Bottom-up, it is `attributes.friendly_name`. The list example in `raw/get-states.txt` leaves `attributes` empty. The same pinned page's single-entity example and its history example name `friendly_name`. The read catalog projects that path as `name`. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: friendly name
Synonyms: display name, entity name
Alignment: https://schema.org/name

### unit

The unit of measurement, when the attributes carry one. Bottom-up, it is `attributes.unit_of_measurement`. The history example on the pinned page names that attribute. The read catalog projects that path as `unit`. Top-down, that text is the schema.org unitText (https://schema.org/unitText).

Preferred label: measurement unit
Synonyms: unit of measurement, reading unit
Alignment: https://schema.org/unitText

### last_changed

When this state last changed. Bottom-up, it is the payload field `last_changed` in `raw/get-states.txt`, an ISO 8601 timestamp in the pinned example. Top-down, that timestamp is the schema.org dateModified (https://schema.org/dateModified).

Preferred label: last changed
Synonyms: change time, state time
Alignment: https://schema.org/dateModified

## Notes

`last_updated` and any attribute other than the friendly name and the unit stay on the payload and are not projected. A secret-like attribute key is redacted to a presence marker before the row is stored.
