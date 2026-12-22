# host_name

The single highest-session hostname returned for a property in the report window. The record key joins property ID, hostname, and row position. The `host_name` payload comes from a row in `raw/run-report.txt`.

Preferred label: Leading website hostname
Synonyms: top hostname, busiest host
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The collector key described above.

Preferred label: leading website hostname record key
Synonyms: staged record key, row identifier

### property_id

The numeric property identifier is staged as text from the request path.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### host

The `dimensions.hostName` value.

Preferred label: website hostname
Synonyms: web host, site hostname

### sessions

The integer value of `metrics.sessions` for the dimensions on this row.

Preferred label: session count
Synonyms: visits, traffic sessions
