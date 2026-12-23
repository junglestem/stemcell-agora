# account_usage

One resource the account is using. The collector stages each object from `raw/get-usages.txt` (`GET /ResourceUsage/get_usages`), including email and database rows. The record key is the object's `id` when it is present, otherwise the index in the list.

Preferred label: account usage
Synonyms: resource usage, cPanel statistic

## Fields

### source_record

The collector's record key: the resource `id` when it is present, otherwise the index. The read catalog adds this key beside the payload.

Preferred label: usage record key
Synonyms: staged usage key, resource key

### id

The resource's reference name. Bottom-up, it is the payload field `id` in `raw/get-usages.txt`. The pinned list includes `disk_usage`, `bandwidth`, `email_accounts`, and `mysql_databases`, and it says some names appear only when that service is enabled. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: resource identifier
Synonyms: usage id, resource name
Alignment: https://schema.org/identifier

### usage

The resource's current usage. Bottom-up, it is the payload field `usage` in `raw/get-usages.txt`. The pinned schema types it as an integer. The read catalog projects it as a decimal. The pinned `formatter` says whether the number is bytes, a percent, or another unit, and the catalog does not project `formatter`. This field cites no standard term.

Preferred label: current usage
Synonyms: amount used, usage value

### maximum

The resource's maximum, when the account has one. Bottom-up, it is the payload field `maximum` in `raw/get-usages.txt`. The pinned schema types it as an integer or null, and null means an unlimited quota. The read catalog projects a decimal, so a null maximum is empty. This field cites no standard term.

Preferred label: usage maximum
Synonyms: quota, usage limit

## Notes

`description`, `formatter`, `url`, and `error` stay on the stored object and are not projected. The pinned page says which `id` values appear depends on the server profile.
