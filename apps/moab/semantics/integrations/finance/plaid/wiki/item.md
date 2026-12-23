# item

One Plaid Item: the link between the access token and an institution. The payload is the `item` object from `raw/accounts-get.txt` (`POST /accounts/get`). The pinned text calls it metadata about the Item. No FIBO class is this object. `institution_id` names a financial institution, which FIBO defines as FinancialInstitution (https://spec.edmcouncil.org/fibo/ontology/FBC/FunctionalEntities/FinancialServicesEntities/FinancialInstitution). This page does not redefine that class.

Preferred label: Plaid item
Synonyms: linked item, institution link

## Fields

### source_record

The collector's record key: the `item_id`. The read catalog adds this key beside the payload. The row's account scope is that same item id.

Preferred label: item record key
Synonyms: staged item key, item key

### item_id

Plaid's identifier for this Item. Bottom-up, it is the payload field `item_id` in `raw/accounts-get.txt`. The pinned text says the id is unique and case-sensitive, and that linking the same account twice yields two Items. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: item identifier
Synonyms: plaid item id, link id
Alignment: https://schema.org/identifier

### institution_id

The Plaid institution id, when the Item has one. Bottom-up, it is the payload field `institution_id` in `raw/accounts-get.txt`. The pinned text says the field is omitted for an Item created without an institution connection. Top-down, the string itself is a schema.org identifier (https://schema.org/identifier). The institution it names is the FIBO FinancialInstitution cited above.

Preferred label: institution identifier
Synonyms: bank id, institution code
Alignment: https://schema.org/identifier

### consent_expiration_time

When this Item's access consent expires, if it expires. Bottom-up, it is the payload field `consent_expiration_time` in `raw/accounts-get.txt`, an ISO 8601 timestamp or null. This field cites no standard term.

Preferred label: consent expiration
Synonyms: consent deadline, access expiry

### update_type

Whether the Item can be updated in the background. Bottom-up, it is the payload field `update_type` in `raw/accounts-get.txt`. The pinned enum is `background` or `user_present_required`. This field cites no standard term.

Preferred label: update type
Synonyms: refresh mode, update mode

### error_code

The Item error code, when the Item is in an error state. Bottom-up, it is `error.error_code` in `raw/accounts-get.txt`. The pinned `PlaidError` text says the code is safe for programmatic use. The read catalog projects that path as `error_code`. This field cites no standard term.

Preferred label: item error code
Synonyms: plaid error, error code

## Notes

The institution name, webhook, and product lists stay on the payload and are not projected. A secret-like key on the payload, including an echoed access token, is redacted to a presence marker.
