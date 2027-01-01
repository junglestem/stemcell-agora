# host_name

One hostname returned for a property across its available reporting history. The record key joins property ID, hostname, and row position. The `host_name` payload comes from a row in `raw/run-report.txt`.

Preferred label: Leading website hostname
Synonyms: Website hostname
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The staged row identifier assembled as described above. This collector key has no column in the supplied GA4 reports.

Preferred label: leading website hostname record key
Synonyms: staged record key, row identifier

### property_id

The numeric GA4 property ID from the report request, staged as text. This is collector context with no column in the supplied reports.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### host

The website hostname staged as `dimensions.hostName`. The supplied reports have no hostname column.

Preferred label: website hostname
Synonyms: web host, site hostname

### sessions

Sessions recorded by GA4 for this row, staged as the integer `metrics.sessions`.

Preferred label: Sessions
Synonyms: session count
