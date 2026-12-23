# dns_record

One DNS record from a Porkbun zone. The payload is one object from `records` in `raw/dns-retrieve.txt` (`POST /dns/retrieve/{domain}`). The pinned text says SOA records and Porkbun's default NS records are excluded. A DNS record is defined in `operations/terms/dns-record.md`. This page does not restate it. Porkbun's name is the fully qualified record name. Porkbun's value key is `content`. Porkbun documents `ttl` as a string of seconds.

Preferred label: Porkbun DNS record
Synonyms: Porkbun zone row, hosted record
Broader: DNS record

## Fields

### source_record

The collector's record key: the lowercased domain, the record type, the record name, and the index of the object in that zone's array, joined with colons. The read catalog adds this key beside the payload.

Preferred label: DNS record key
Synonyms: staged record key, row key

### name

The fully qualified record name. Bottom-up, it is the payload field `name` in `raw/dns-retrieve.txt`. The pinned text calls it the fully-qualified record name. This field cites no standard term.

Preferred label: record name
Synonyms: host label, qualified name

### type

The DNS record type. Bottom-up, it is the payload field `type` in `raw/dns-retrieve.txt`. The pinned text calls it the DNS record type and does not list an enum. This field cites no standard term.

Preferred label: record type
Synonyms: DNS type, RR type

### content

The record's value. Bottom-up, it is the payload field `content` in `raw/dns-retrieve.txt`. The pinned text calls it the record value. This is the value the DNS record term leaves to the vendor key. This field cites no standard term.

Preferred label: record content
Synonyms: record value, rdata

### ttl

How long a resolver may cache this record, in seconds. Bottom-up, it is the payload field `ttl` in `raw/dns-retrieve.txt`. The pinned schema types it as a string. The read catalog projects it as an integer and accepts a numeric string. This field cites no standard term.

Preferred label: time to live
Synonyms: record TTL, cache seconds

## Notes

The record id, priority, and notes stay on the payload and are not projected. A zone that returns `API_ACCESS_DISABLED` has no rows here. It has a `dns_access` row instead.
