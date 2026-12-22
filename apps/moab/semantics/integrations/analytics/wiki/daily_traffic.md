# daily_traffic

One calendar day for a property, ordered by the date dimension. The collector requests up to 100 rows. The record key is property ID and date. The `daily_traffic` payload comes from a row in `raw/run-report.txt`.

Preferred label: Daily traffic
Synonyms: traffic by day, daily visits
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The collector key described above.

Preferred label: daily traffic record key
Synonyms: staged record key, row identifier

### property_id

The numeric property identifier is staged as text from the request path.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### date

The `dimensions.date` value in YYYYMMDD form.

Preferred label: traffic date
Synonyms: report day, activity date

### sessions

The integer value of `metrics.sessions` for the dimensions on this row.

Preferred label: session count
Synonyms: visits, traffic sessions

### users

The integer `metrics.totalUsers` for this day.

Preferred label: total users
Synonyms: user count, distinct visitors
