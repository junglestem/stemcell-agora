# dnssec

One per-domain snapshot from `POST /dns/getDnssecRecords/{domain}`. See the [Porkbun API reference](https://porkbun.com/llms-full.txt).

Preferred label: Porkbun DNSSEC snapshot
Synonyms: registry DNSSEC configuration

## Fields

### source_record

The collector uses the lowercased domain name as the stable snapshot key.

Preferred label: Snapshot record key
Synonyms: staged domain key

### domain

The lowercased domain name requested by the collector.

Preferred label: Porkbun domain name
Synonyms: snapshot domain

### api_access

True when the read succeeded. False when Porkbun returned `API_ACCESS_DISABLED`.

Preferred label: API access flag
Synonyms: API read access

### records

The vendor's `records` map keyed by key tag, exposed as JSON text.

Preferred label: DNSSEC records
Synonyms: key tag records
