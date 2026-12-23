# sensor_reading

The collector stages this data as `prism_sensor`. One retained point from the Influx annotated CSV returned by POST /api/v2/query in `raw/influx-query.txt`. The Flux query takes the last observation in each five-minute series window. The reading start is at most 24 hours back, with up to one hour of cursor overlap. The collector supplies a seven-day pruning cutoff.

Preferred label: PRISM sensor reading
Synonyms: sensor point, five-minute reading

## Fields

### source_record

Device, field, and UTC bucket start separated by slashes. The bucket timestamp is rounded down to five minutes.

Preferred label: PRISM sensor reading record key
Synonyms: collector key, staged identifier

### device

`device` supplies this projection. The Influx devicename tag carried into the payload. It identifies the device defined in `semantics/packs/prism-aviation.toml`.

Preferred label: sensor device identifier
Synonyms: device name
Alignment: https://schema.org/identifier

### field

`field` supplies this projection. The Influx _field series name. See the index for the six accepted values.

Preferred label: sensor series
Synonyms: measurement field

### value

`value` supplies this projection. Finite numeric _value from Influx. Units are not staged.

Preferred label: reading value
Synonyms: sensor sample

### time

`time` supplies this projection. UTC timestamp of the original _time observation at second precision.

Preferred label: observation time
Synonyms: reading timestamp
