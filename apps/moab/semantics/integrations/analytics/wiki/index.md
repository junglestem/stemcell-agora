# Google Analytics

The collector stages Google Analytics 4 traffic reports from the v1beta Data API. Each configured property gets four reports using the date range from 28 days ago through yesterday. The staged row contains the property ID, named dimensions, and integer metrics. The account scope is the property ID.

Preferred label: Google Analytics 4
Synonyms: GA4, website traffic analytics

## Outside the read catalog

A failed property has a `property` failure marker. Top-page and traffic-source payloads carry `metrics.totalUsers` in addition to the projected fields. Each report uses its own row limit and ordering, so top lists are ranked subsets.

## Draft provenance

The row shapes come from the collector and read catalog and the method definition comes from the pinned Google reference. Dublin Core terms describe report rows where applicable. These are draft descriptions.
