# ads_insight

Daily Ads reporting at campaign, ad set or ad level. These fields describe Ads reporting outside the Facebook Page dashboard.

Preferred label: Meta Ads insights
Synonyms: ads insight data

## Fields

### source_record

The collector identifies this staged row by the ad account, report level, asset ID and start date.

Preferred label: Staged record key
Synonyms: collector record identifier, row key

### account_id

Identifier of the account associated with the Ads report.

Preferred label: Ad account ID
Synonyms: account identifier

### account_currency

Currency code requested with the Ads report, used to interpret spend.

Preferred label: Ads reporting currency
Synonyms: spend currency

### level

Grouping selected by the collector for the Ads request. It requests campaign, adset and ad levels.

Preferred label: Ads report level
Synonyms: aggregation level

### campaign_id

Campaign identifier carried with the report row.

Preferred label: Campaign ID
Synonyms: campaign identifier

### campaign_name

Campaign name carried with the report row.

Preferred label: Campaign name
Synonyms: campaign display label

### adset_id

Ad set identifier when requested at the ad set or ad level.

Preferred label: Ad set ID
Synonyms: ad set identifier

### adset_name

Ad set name when requested at the ad set or ad level.

Preferred label: Ad set name
Synonyms: ad set display label

### ad_id

Ad identifier when requested at the ad level.

Preferred label: Ad ID
Synonyms: ad identifier

### ad_name

Ad name when requested at the ad level.

Preferred label: Ad name
Synonyms: ad display label

### date_start

Start date of the Ads reporting interval.

Preferred label: Ads reporting start
Synonyms: reporting interval start

### date_stop

End date of the Ads reporting interval.

Preferred label: Ads reporting end
Synonyms: reporting interval end

### spend

Spend projected from the report row in the account currency.

Preferred label: Ads spend
Synonyms: reported advertising cost

### impressions

Impression count projected from the Ads report for the interval and level.

Preferred label: Ad impressions
Synonyms: ad display count

### reach

Reach count projected from the Ads report for the interval and level.

Preferred label: Ad reach
Synonyms: reported audience size

### clicks

Click count projected from the Ads report for the interval and level.

Preferred label: Ad clicks
Synonyms: ad click count

### ctr

Click-through rate projected from the report's ctr value.

Preferred label: Ads click-through rate
Synonyms: click-through percentage
