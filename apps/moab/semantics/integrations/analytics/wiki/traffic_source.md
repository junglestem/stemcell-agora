# traffic_source

One session source and medium pair for a property, across the available reporting history. The record key joins property ID, source, medium, and row position. The `traffic_source` payload comes from a Data API report row.

Preferred label: Traffic source
Synonyms: acquisition source, traffic channel
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The collector key described above.

Preferred label: traffic source record key
Synonyms: staged record key, row identifier

### property_id

The numeric property identifier is staged as text from the request path.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### source

The `dimensions.sessionSource` value.

Preferred label: session source
Synonyms: referral source, acquisition source

### medium

The `dimensions.sessionMedium` value.

Preferred label: session medium
Synonyms: acquisition medium, marketing medium

### sessions

The integer value of `metrics.sessions` for the dimensions on this row.

Preferred label: session count
Synonyms: visits, traffic sessions

### users

The integer `metrics.totalUsers` for this source and medium.

Preferred label: Total users
Synonyms: user count, distinct visitors
