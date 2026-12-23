# dns_record

One DNS record from a GoDaddy zone. The payload is one `DNSRecord` from `raw/list-records.txt`. The collector reads `GET /v1/domains/{domain}/records` and stages every object in the array, including types other than A, CNAME, and MX. A DNS record is defined in `operations/terms/dns-record.md`. This page does not restate it. GoDaddy's name is the relative label (`@` for the apex). GoDaddy's value key is `data`. GoDaddy documents `ttl` as an integer.

Preferred label: GoDaddy DNS record
Synonyms: GoDaddy zone row, hosted record
Broader: DNS record

## Fields

### source_record

The collector's record key: the lowercased domain, the record type, the record name, and the index of the object in that zone's array, joined with colons. The read catalog adds this key beside the payload.

Preferred label: DNS record key
Synonyms: staged record key, row key

### name

The record's name as GoDaddy returns it. Bottom-up, it is the payload field `name` in `raw/list-records.txt`. The pinned `DNSRecord` lists the property and does not describe it. This field cites no standard term.

Preferred label: record name
Synonyms: host label, relative name

### type

The DNS record type. Bottom-up, it is the payload field `type` in `raw/list-records.txt`. The pinned enum is A, AAAA, CAA, CNAME, MX, NS, SOA, SRV, and TXT. This field cites no standard term.

Preferred label: record type
Synonyms: DNS type, RR type

### data

The record's value. Bottom-up, it is the payload field `data` in `raw/list-records.txt`. The pinned `DNSRecord` lists the property and does not describe it. This is the value the DNS record term leaves to the vendor key. This field cites no standard term.

Preferred label: record data
Synonyms: record value, rdata

### ttl

How long a resolver may cache this record, in seconds. Bottom-up, it is the payload field `ttl` in `raw/list-records.txt`, an integer in the pinned schema. This field cites no standard term.

Preferred label: time to live
Synonyms: record TTL, cache seconds

## Notes

A 404 for the zone stages no records. Port, priority, protocol, service, and weight stay on the payload and are not projected. The pinned spec's recordGet path includes `{type}` and `{name}`. The collector omits both and keeps the whole array.
