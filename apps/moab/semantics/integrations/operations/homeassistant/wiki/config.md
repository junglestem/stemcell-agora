# config

The Home Assistant instance configuration. The collector stores one row, with record key `config`. The payload is the JSON object from `raw/get-config.txt` (`GET /api/config`). The pinned example names the location, the time zone, the unit system, and the version.

Preferred label: instance configuration
Synonyms: core configuration, HA configuration

## Fields

### source_record

The collector's record key for this single object: the literal `config`. The read catalog adds this key beside the payload.

Preferred label: configuration record key
Synonyms: staged config key, singleton key

### location_name

The name configured for this instance's location. Bottom-up, it is the payload field `location_name` in `raw/get-config.txt`. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: location name
Synonyms: home name, place name
Alignment: https://schema.org/name

### version

The Home Assistant version string. Bottom-up, it is the payload field `version` in `raw/get-config.txt`. The pinned example shows an old version string. The collector stores whatever the instance returns. Top-down, that string is the schema.org softwareVersion (https://schema.org/softwareVersion).

Preferred label: core version
Synonyms: software version, instance version
Alignment: https://schema.org/softwareVersion

### time_zone

The instance's time zone name. Bottom-up, it is the payload field `time_zone` in `raw/get-config.txt`. This field cites no standard term.

Preferred label: time zone
Synonyms: timezone, local zone

### state

The core state of the instance, when the configuration object includes it. The pinned example in `raw/get-config.txt` does not show this field. The read catalog still projects `state` from the configuration payload. This field cites no standard term.

Preferred label: core state
Synonyms: running state, instance state

### length_unit

The length unit the instance is configured to use. Bottom-up, it is `unit_system.length` in `raw/get-config.txt`. The read catalog projects that path as `length_unit`. Top-down, that text is the schema.org unitText (https://schema.org/unitText).

Preferred label: length unit
Synonyms: distance unit, unit system length
Alignment: https://schema.org/unitText

## Notes

Mass, temperature, and volume stay on `unit_system` and are not projected. Components, coordinates, and elevation stay on the payload and are not projected.
