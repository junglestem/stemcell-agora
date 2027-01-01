# instagram_account_insight

Measurements requested for a linked Instagram business account. The collector can stage time-series points and window totals.

Preferred label: Instagram account insights
Synonyms: instagram account insight data

## Fields

### source_record

The collector identifies this staged row by the asset ID, measure name, reporting period and staged end time.

Preferred label: Staged record key
Synonyms: collector record identifier, row key

### account_id

The Instagram business account identifier used to scope the insight request.

Preferred label: Instagram business account account key
Synonyms: account identifier

### asset_id

Identifier of the Instagram business account whose metric is reported.

Preferred label: Instagram business account ID
Synonyms: measured asset identifier

### metric

Raw measure name carried by the insight response, such as views or reach when returned.

Preferred label: Instagram insight metric
Synonyms: measure identifier, source metric name

### period

Reporting interval carried by the response, such as day. This is separate from the request's date range.

Preferred label: Insight period
Synonyms: reporting interval

### start_date

Projected start date. The collector sets it for a window total and leaves it empty for a time-series point.

Preferred label: Insight window start
Synonyms: window opening date

### end_time

The projection exposes the period end as a date from the staged end_time text. For a window total the collector uses the request's end date when available.

Preferred label: Insight end date
Synonyms: window closing date

### value

Numeric projection of the returned point or window total for the named Instagram measure.

Preferred label: Insight value
Synonyms: metric result, reported value
