# dns_record

One line from a parsed DNS zone. The collector stages each object in the array from `raw/parse-zone.txt` (`GET /DNS/parse_zone`). A DNS record is defined in `operations/terms/dns-record.md`. This page does not restate it. The read model yields a catalog row only when `type` is `record` and `record_type` is a string. It decodes `dname_b64` and `data_b64` and projects the catalog fields below. The zone in the record key is the domain the collector asked for, lowercased. Subdomain zones are not requested.

Preferred label: cPanel DNS record
Synonyms: cPanel zone line, parsed record
Broader: DNS record

## Fields

### source_record

The collector's record key: the lowercased zone, a colon, and the line's index in the parsed array. The read catalog adds this key beside the payload.

Preferred label: DNS record key
Synonyms: staged record key, zone line key

### domain

The zone this line belongs to. Bottom-up, the read model takes the zone from the record key, the text before the last colon. The pinned query parameter `zone` is that zone name. This field cites no standard term.

Preferred label: zone name
Synonyms: DNS zone, zone domain

### type

The resource record's type. Bottom-up, the read model copies `record_type` from `raw/parse-zone.txt`. The pinned `ResponseRR` schema describes `record_type` as the resource record's type, with example `MX`. This is not the line's `type`, which is `record`, `control`, or `comment`. This field cites no standard term.

Preferred label: record type
Synonyms: DNS type, RR type

### name

The record's owner, relative to the zone when the decoded name matches it. Bottom-up, the read model base64-decodes `dname_b64`, lowercases it, strips a trailing dot, and uses `@` when the name is the zone. The pinned schema says a decoded owner that lacks a trailing period is a subdomain of the zone. This field cites no standard term.

Preferred label: record name
Synonyms: owner name, relative name

### value

The record's content. Bottom-up, the read model base64-decodes each string in `data_b64`. For `MX` with at least two parts, the value is the second part with a trailing dot removed. For `TXT`, the parts are concatenated. Otherwise the parts are joined with spaces, and a trailing dot is removed for `CNAME` and `NS`. The pinned schema describes `data_b64` as the resource record's content, encoded to base64. This is the value the DNS record term leaves to the vendor key. This field cites no standard term.

Preferred label: record value
Synonyms: record content, rdata

### ttl

How long a resolver may cache this record, in seconds. Bottom-up, it is the payload field `ttl` on `ResponseRR` in `raw/parse-zone.txt`, an integer with a minimum of 0. The read catalog projects that integer. This field cites no standard term.

Preferred label: time to live
Synonyms: record TTL, cache seconds

### priority

The MX priority, when the decoded content has one. Bottom-up, for an `MX` record the read model takes the first decoded `data_b64` part as `priority` and does not read a separate vendor field. The pinned `ResponseRR` schema does not list priority. This field cites no standard term.

Preferred label: MX priority
Synonyms: mail priority, preference

## Notes

Control and comment lines are staged and are not yielded as catalog rows. `line_index` stays on the stored object and is not projected. A zone that cannot be parsed is a failed `dns_zone` row, which the read catalog excludes.
