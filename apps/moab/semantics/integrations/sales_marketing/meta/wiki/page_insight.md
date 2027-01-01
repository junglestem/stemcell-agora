# page_insight

One Page insight point per metric, reported period and end time. The inventory observed scalar values. The field named metric carries the raw measure identifier.

Preferred label: Facebook Page Insights
Synonyms: page insight data

## Fields

### source_record

The collector identifies this staged row by the asset ID, measure name, reporting period and staged end time.

Preferred label: Staged record key
Synonyms: collector record identifier, row key

### account_id

The Facebook Page identifier used to scope the insight request.

Preferred label: Facebook Page account key
Synonyms: account identifier

### asset_id

Identifier of the Facebook Page whose metric is reported.

Preferred label: Facebook Page ID
Synonyms: measured asset identifier

### metric

Raw Page Insights measure name. Views uses page_media_view, which counts content plays or displays. The separate page_total_media_view_unique measure counts unique viewers. Engagement uses page_post_engagements and includes reactions, comments, shares and other post interactions. Total followers uses page_follows, and Unfollows uses page_daily_unfollows_unique.

Preferred label: Page Insights metric
Synonyms: measure identifier, source metric name

### period

Reporting interval carried by the response, such as day. This is separate from the request's date range.

Preferred label: Insight period
Synonyms: reporting interval

### start_date

Projected start date. The collector sets it for a window total, and the inventory's Page time-series points carried null here.

Preferred label: Insight window start
Synonyms: window opening date

### end_time

The projection exposes the period end as a date from the staged end_time text. For a window total the collector uses the request's end date when available.

Preferred label: Insight end date
Synonyms: window closing date

### value

Numeric result for the Page Insights measure identified by metric, such as the number of Views for page_media_view or the count of Unfollows for page_daily_unfollows_unique. The inventory observed scalar numbers.

Preferred label: Insight value
Synonyms: metric result, reported value

## Notes

The Views dashboard vocabulary includes 3-second views, 1-minute views and Watch time. These are outside the staged Page Insights measures. Reactions, Comments and Shares appear as dashboard components of engagement. The staged Engagement measure is an aggregate and has no separate components in this projection.

The dashboard breaks Views and Engagement down by Followers and Non-followers. It also shows Views by content type using Photo, Link, Other, Multi photo and Text. Meta documents is_from_followers as a Views breakdown, and this collector requests scalar Views without that breakdown. The staged Page Insights projection has no audience split or content-type field.

Net follows by content type, Where your views came from (Traffic/Source), Age & gender, Country, Cities and Top fans can be legitimately empty until a Page has enough activity. These panels are dashboard context and have no fields in this projection. An empty panel has no implied zero.

Meta's older impressions names include page_impressions and page_impressions_unique. Keep those names distinct from the current Views and unique-viewer measures.
