# Google Analytics

The collector pages through Google Analytics 4 reports for each configured property across its available history. It stages named dimensions and integer metrics for host, daily traffic, page, acquisition, and event rows. Property metadata drives additional metric totals and dimension breakdowns. The account scope is the property ID.

Preferred label: Google Analytics 4
Synonyms: GA4, website traffic analytics

## Outside the read catalog

A failed report or metadata read produces a `property` failure marker. The `report_page` dataset retains the full response pages, including rows, headers, row count, response metadata, and quota information. The `report_metadata` dataset retains definitions for the dimensions and metrics advertised by the property. See the exposure guard for the reasons these operational datasets are excluded.

## Draft provenance

The row shapes come from the collector and read catalog and the method definition comes from the pinned Google reference. Dublin Core terms describe report rows where applicable. These are draft descriptions.
