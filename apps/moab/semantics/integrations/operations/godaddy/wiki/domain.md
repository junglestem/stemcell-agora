# domain

One GoDaddy domain the collector listed. The payload is one `DomainSummary` object from `raw/list-domains.txt` (`GET /v1/domains`). The registered domain is defined in `operations/terms/registered-domain.md`. This page does not restate it. The collector stores the object GoDaddy returned and lowercases the domain name for the record key.

Preferred label: GoDaddy domain
Synonyms: GoDaddy registration, listed domain
Broader: registered domain

## Fields

### source_record

The collector's record key: the domain name, lowercased. The read catalog adds this key beside the payload. It is not a separate field in `raw/list-domains.txt`.

Preferred label: domain record key
Synonyms: staged domain key, zone key

### domain

The domain name on this row. Bottom-up, it is the payload field `domain` in `raw/list-domains.txt`, described there as the name of the domain. The collector lowercases the record key and retains this vendor value in the payload. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: GoDaddy domain name
Synonyms: registered name, apex name
Alignment: https://schema.org/identifier

### status

The registrar's processing status for this domain. Bottom-up, it is the payload field `status` in `raw/list-domains.txt`. The pinned text says `ACTIVE` means all is well, an `AWAITING` status means the registrar is waiting on the end user, and a `CANCELLED` status means the domain has been cancelled. This field cites no standard term.

Preferred label: GoDaddy status
Synonyms: registration status, domain status

### expires

When this registration expires. Bottom-up, it is the payload field `expires` in `raw/list-domains.txt`, the date and time the pinned text describes. The registered domain's expiration is the term in `operations/terms/registered-domain.md`. This page only names GoDaddy's key. This field cites no standard term.

Preferred label: GoDaddy expiration
Synonyms: expiry time, expiration date

### renew_auto

Whether GoDaddy will renew this domain automatically. Bottom-up, it is the payload field `renewAuto` in `raw/list-domains.txt`, true or false. The read catalog projects it as `renew_auto`. This field cites no standard term.

Preferred label: automatic renewal
Synonyms: auto renew, renew automatically

## Notes

Contacts, nameservers, and the transfer `authCode` are optional `includes` on `GET /v1/domains`. This collector sends `limit` and, when paging, `marker`, and does not request them, so they are not on the staged payload. `locked` and `privacy` stay on the staged payload and are not projected.
