# nameservers

One per-domain snapshot from `POST /domain/getNs/{domain}`. See the [Porkbun API reference](https://porkbun.com/llms-full.txt).

Preferred label: Porkbun nameserver snapshot
Synonyms: registry delegation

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

### nameservers

The vendor's unordered `ns` list, exposed as JSON text.

Preferred label: Authoritative nameservers
Synonyms: delegated name servers
