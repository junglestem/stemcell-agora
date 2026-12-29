# glue

One per-domain snapshot from `POST /domain/getGlue/{domain}`. See the [Porkbun API reference](https://porkbun.com/llms-full.txt).

Preferred label: Porkbun glue snapshot
Synonyms: registry host objects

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

### glue

The vendor's `glue` list of host objects and their IPv4 and IPv6 addresses, exposed as JSON text.

Preferred label: Glue records
Synonyms: host address records

### hosts

The vendor's `hosts` list of hostname and address-object pairs, exposed as JSON text.

Preferred label: Legacy glue pairs
Synonyms: host address pairs
