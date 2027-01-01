# traffic_source

One session source and medium pair for a property, across the available reporting history. The record key joins property ID, source, medium, and row position. The `traffic_source` payload comes from a Data API report row.

Preferred label: Traffic source
Synonyms: acquisition source
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The staged row identifier assembled as described above. This collector key has no column in the supplied GA4 reports.

Preferred label: traffic source record key
Synonyms: staged record key, row identifier

### property_id

The numeric GA4 property ID from the report request, staged as text. This is collector context with no column in the supplied reports.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### source

The source that GA4 attributed to the session, staged as `dimensions.sessionSource`. The supplied acquisition report groups by the separate Session primary channel group (Default Channel Group) dimension, with Direct and Organic Social among the observed groups.

Preferred label: session source
Synonyms: referral source, acquisition source

### medium

The medium that GA4 attributed to the session, staged as `dimensions.sessionMedium`. The supplied acquisition report groups by Session primary channel group (Default Channel Group).

Preferred label: session medium
Synonyms: acquisition medium, marketing medium

### sessions

Sessions recorded by GA4 for this row, staged as the integer `metrics.sessions`.

Preferred label: Sessions
Synonyms: session count

### users

Total users counts distinct users for this source and medium, staged as the integer `metrics.totalUsers`. The supplied reports display the separate Active users metric.

Preferred label: Total users
Synonyms: user count, distinct visitors
