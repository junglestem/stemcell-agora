# domain

One Porkbun domain the collector listed. The payload is one object from `domains` in `raw/domain-list-all.txt` (`POST /domain/listAll`), with the key pair removed. The registered domain is defined in `operations/terms/registered-domain.md`. This page does not restate it. The collector lowercases the domain name for the record key. An external domain (`notLocal` set) is still one of these rows.

Preferred label: Porkbun domain
Synonyms: Porkbun registration, listed domain
Broader: registered domain

## Fields

### source_record

The collector's record key: the domain name, lowercased. The read catalog adds this key beside the payload.

Preferred label: domain record key
Synonyms: staged domain key, zone key

### domain

The domain name on this row. Bottom-up, it is the payload field `domain` in `raw/domain-list-all.txt`. The collector lowercases the record key and retains this vendor value in the payload. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: Porkbun domain name
Synonyms: registered name, apex name
Alignment: https://schema.org/identifier

### status

The registration status. Bottom-up, it is the payload field `status` in `raw/domain-list-all.txt`. The pinned text describes it as the domain registration status, for example `ACTIVE`. This field cites no standard term.

Preferred label: Porkbun status
Synonyms: registration status, domain status

### expiry_date

When this registration expires. Bottom-up, it is the payload field `expireDate` in `raw/domain-list-all.txt`. The pinned schema types that property as a string. The read catalog projects it as `expiry_date`. The registered domain's expiration is the term in `operations/terms/registered-domain.md`. This page only names Porkbun's key. This field cites no standard term.

Preferred label: Porkbun expiration
Synonyms: expiry time, expiration date

### labels

The optional labels returned by Porkbun when the collector sends `includeLabels=yes`. The payload retains the vendor list of objects and the read catalog exposes it as JSON text.

Preferred label: Domain labels
Synonyms: Porkbun tags

## Notes

`notLocal`, `apiAccess`, auto-renew, lock, and privacy stay on the payload and are not projected. `notLocal` set means the zone is not requested. It does not by itself create a `dns_access` row.
