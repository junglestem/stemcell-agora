# daily_traffic

One calendar day for a property, ordered by the date dimension. The collector requests up to 100 rows. The record key is property ID and date. The `daily_traffic` payload comes from a row in `raw/run-report.txt`.

Preferred label: Daily traffic
Synonyms: traffic by day, daily visits
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The staged row identifier assembled as described above. This collector key has no column in the supplied GA4 reports.

Preferred label: daily traffic record key
Synonyms: staged record key, row identifier

### property_id

The numeric GA4 property ID from the report request, staged as text. This is collector context with no column in the supplied reports.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### date

The report date staged as `dimensions.date` in YYYYMMDD form. Reporting for the jungleSTEM property began on December 28, 2026. Earlier dates have no collected activity.

Preferred label: traffic date
Synonyms: report day, activity date

### sessions

Sessions recorded by GA4 for this row, staged as the integer `metrics.sessions`.

Preferred label: Sessions
Synonyms: session count

### users

Total users counts distinct users for this day, staged as the integer `metrics.totalUsers`. The supplied reports display the separate Active users metric.

Preferred label: Total users
Synonyms: user count, distinct visitors
