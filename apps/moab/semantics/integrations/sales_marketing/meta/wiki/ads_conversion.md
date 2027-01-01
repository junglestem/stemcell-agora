# ads_conversion

One action or conversion item expanded from an Ads report row. These measures describe Ads reporting outside the Facebook Page dashboard.

Preferred label: Meta Ads actions and conversions
Synonyms: ads conversion data

## Fields

### source_record

The collector identifies this staged row by the parent Ads report key, measure and action type.

Preferred label: Staged record key
Synonyms: collector record identifier, row key

### account_id

Identifier of the account associated with the Ads report.

Preferred label: Ad account ID
Synonyms: account identifier

### level

Grouping selected by the collector for the Ads request. It requests campaign, adset and ad levels.

Preferred label: Ads report level
Synonyms: aggregation level

### campaign_id

Campaign identifier carried with the report row.

Preferred label: Campaign ID
Synonyms: campaign identifier

### adset_id

Ad set identifier when requested at the ad set or ad level.

Preferred label: Ad set ID
Synonyms: ad set identifier

### ad_id

Ad identifier when requested at the ad level.

Preferred label: Ad ID
Synonyms: ad identifier

### date_start

Start date of the Ads reporting interval.

Preferred label: Ads reporting start
Synonyms: reporting interval start

### date_stop

End date of the Ads reporting interval.

Preferred label: Ads reporting end
Synonyms: reporting interval end

### measure

Identifies the parent list the collector expanded, either actions or conversions.

Preferred label: Ads measure group
Synonyms: source list name

### action_type

Type identifier carried by the action or conversion item.

Preferred label: Ads action type
Synonyms: action identifier

### value

Numeric projection of the selected action or conversion item's value.

Preferred label: Ads action value
Synonyms: metric result, reported value
