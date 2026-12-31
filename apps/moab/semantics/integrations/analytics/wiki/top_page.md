# top_page

One page path for a property, across the available reporting history. The record key joins property ID, page path, and row position. The `top_page` payload comes from a Data API report row.

Preferred label: Top page traffic
Synonyms: popular pages, most viewed pages
Alignment: https://www.dublincore.org/specifications/dublin-core/dcmi-type-vocabulary/#Dataset

## Fields

### source_record

The collector key described above.

Preferred label: top page traffic record key
Synonyms: staged record key, row identifier

### property_id

The numeric property identifier is staged as text from the request path.

Preferred label: Analytics property identifier
Synonyms: GA4 property ID, reporting property

### page

The `dimensions.pagePath` value for this row.

Preferred label: page path
Synonyms: URL path, page pathname

### views

The integer `metrics.screenPageViews` for this page path.

Preferred label: page view count
Synonyms: page views, screen page views

### users

The integer `metrics.totalUsers` for this page path.

Preferred label: Total users
Synonyms: user count, distinct visitors
