# email_forwarding

One per-domain snapshot from `POST /email/getForwards/{domain}`. See the [Porkbun API reference](https://porkbun.com/llms-full.txt).

Preferred label: Porkbun email forwarding snapshot
Synonyms: domain mail forwarding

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

### forwards

The vendor's `forwards` list of addresses and destination mailboxes, exposed as JSON text.

Preferred label: Email forwarding rules
Synonyms: mail aliases

### limits

The vendor's `limits` object with used and maximum forward counts, exposed as JSON text.

Preferred label: Email forwarding limits
Synonyms: mail forward quota

### dns_configured

The vendor's `dnsConfigured` flag indicates whether the apex MX records in the Porkbun zone point to Porkbun forwarding.

Preferred label: Forwarding DNS configuration
Synonyms: forwarding MX status
