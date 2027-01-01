# ad_account_profile

One ad account returned by discovery. These are account settings and balances outside the Facebook Page dashboard.

Preferred label: Meta ad account profile
Synonyms: ad account profile data

## Fields

### source_record

The collector identifies this staged row by the ad account object ID.

Preferred label: Staged record key
Synonyms: collector record identifier, row key

### id

The prefixed identifier of the ad account object.

Preferred label: Ad account object ID
Synonyms: object identifier

### account_id

The account identifier returned separately from the prefixed object ID.

Preferred label: Ad account ID
Synonyms: account identifier

### name

Display name configured on the ad account.

Preferred label: Ad account name
Synonyms: display title

### account_status

Numeric status code returned by the ad account profile.

Preferred label: Ad account status code
Synonyms: account state code

### disable_reason

Numeric reason code returned by the ad account profile for disablement.

Preferred label: Ad account disable code
Synonyms: disablement reason

### currency

Currency code carried by the account profile.

Preferred label: Ad account currency
Synonyms: currency denomination

### timezone_id

Numeric identifier for the time zone configured on the account.

Preferred label: Ad account time zone ID
Synonyms: time zone identifier

### timezone_name

Name of the time zone configured on the account.

Preferred label: Ad account time zone
Synonyms: named account zone

### timezone_offset_hours_utc

Account time zone offset from UTC, in hours.

Preferred label: Ad account UTC offset
Synonyms: UTC offset in hours

### business_country_code

Country code requested for the ad account business, if supplied. The staged inventory sample did not contain this field.

Preferred label: Business country code
Synonyms: account business country

### amount_spent

Amount spent reported in the ad account profile. The inventory observed a numeric string.

Preferred label: Account amount spent
Synonyms: reported account spend

### balance

Balance reported in the ad account profile. The inventory observed a numeric string.

Preferred label: Ad account balance
Synonyms: reported account funds

### spend_cap

Spending cap reported in the ad account profile. The inventory observed a numeric string.

Preferred label: Account spending cap
Synonyms: spend ceiling
