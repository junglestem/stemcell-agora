# ssl_cert

One domain covered by a certificate on the account. The collector stages each object from `raw/list-certs.txt` (`GET /SSL/list_certs`). The read model yields one catalog row per string in `domains` when `domain_is_configured` is 1. A missing `domain_is_configured` is treated as installed. It reads the issuer from `issuer.organizationName` or, when that is absent, `issuer.commonName`. It reads `not_after` as seconds since the Unix epoch and projects a date, a day count, and an expiry window. Several domain rows from one certificate share that certificate's record key.

Preferred label: installed certificate
Synonyms: TLS certificate, account certificate

## Fields

### source_record

The collector's record key for the stored certificate: the UAPI `id` when it is present, otherwise the index in the list. Every domain row that certificate yields keeps this same key. The read catalog adds it beside the projected row.

Preferred label: certificate record key
Synonyms: staged certificate key, cert id key

### domain

One domain the certificate covers, lowercased. Bottom-up, it is one string from `domains` in `raw/list-certs.txt`. The pinned schema describes `domains` as the list of domains that the certificate covers. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: certificate domain
Synonyms: covered domain, cert hostname
Alignment: https://schema.org/name

### issuer

The issuer name the read model keeps. Bottom-up, it is `issuer.organizationName` when that string is present, otherwise `issuer.commonName`. The pinned schema describes `organizationName` as the certificate's organization and `commonName` as the issuer's name. This field cites no standard term.

Preferred label: certificate issuer
Synonyms: issuing organization, issuer name

### expires

The expiration date, as a calendar date in UTC. Bottom-up, the read model converts `not_after` from `raw/list-certs.txt`. The pinned schema describes `not_after` as the certificate's expiration date, an integer. The example is a Unix timestamp. A value that is not a timestamp yields no row. This field cites no standard term.

Preferred label: expiration date
Synonyms: certificate expiry, not after date

### days_to_expiry

How many days remain until `expires`, counted from the date of the read. Bottom-up, the read model subtracts that date from `expires`. The pinned schema does not list this count. This field cites no standard term.

Preferred label: days until expiry
Synonyms: days remaining, expiry countdown

### expiry_window

Which expiry band the day count falls in. Bottom-up, the read model labels a negative count `expired`, then `within_30`, `31_60`, `61_90`, and `beyond_90`. The pinned schema does not list this label. This field cites no standard term.

Preferred label: expiry window
Synonyms: expiry band, certificate window

## Notes

A certificate whose `domain_is_configured` is present and not 1 yields no catalog row. The collector still stores it. `friendly_name`, `not_before`, `is_self_signed`, and the key and subject properties stay on the stored object and are not projected.
