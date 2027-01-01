# top_page

One page path for a property, across the available reporting history. The record key joins property ID, page path, and row position. The `top_page` payload comes from a Data API report row.

Preferred label: Top page traffic
Synonyms: popular pages, most viewed pages
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The staged row identifier assembled as described above. This collector key has no column in the supplied GA4 reports.

Preferred label: top page traffic record key
Synonyms: staged record key, row identifier

### property_id

The numeric GA4 property ID from the report request, staged as text. This is collector context with no column in the supplied reports.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### page

The URL path staged as `dimensions.pagePath`. The supplied Views report groups by the separate Page title and screen class dimension.

Preferred label: page path
Synonyms: URL path, page pathname

### views

Views counts page and screen views, including repeat views. This projection stages the integer `metrics.screenPageViews` grouped by page path.

Preferred label: Views
Synonyms: page views, screen page views

### users

Total users counts distinct users for this page path, staged as the integer `metrics.totalUsers`. The supplied reports display the separate Active users metric.

Preferred label: Total users
Synonyms: user count, distinct visitors
