# dns_access

A zone the collector could not read because Porkbun returned `API_ACCESS_DISABLED`. The row is not a vendor object. The collector writes `{"domain": <name>, "api_access": false}` when `POST /dns/retrieve/{domain}` comes back with that code, as `raw/dns-retrieve.txt` records. The code means the domain is not opted in to API access. `raw/domain-list-all.txt` says `apiAccess` on the domain list shows that opt-in.

Preferred label: DNS API access
Synonyms: API access row, disabled zone

## Fields

### source_record

The collector's record key: the lowercased domain name. The read catalog adds this key beside the payload.

Preferred label: access record key
Synonyms: staged access key, domain key

### domain

The domain whose zone was refused. Bottom-up, it is the `domain` value the collector wrote, the same lowercased name as the domain row. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: refused domain name
Synonyms: refused zone, zone name
Alignment: https://schema.org/identifier

### api_access

Whether the DNS API could be read. The collector writes false for this diagnostic. The read catalog projects it as a boolean. This field cites no standard term.

Preferred label: API access flag
Synonyms: zone API enabled, access opted in

## Notes

An external domain (`notLocal` set) does not get one of these rows. The zone is skipped and only the domain row is staged. A DNS error other than `API_ACCESS_DISABLED` fails the poll and stages nothing for that response.
