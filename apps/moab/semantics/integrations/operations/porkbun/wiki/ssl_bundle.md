# ssl_bundle

One per-domain snapshot from `POST /ssl/retrieve/{domain}`. See the [Porkbun API reference](https://porkbun.com/llms-full.txt).

Preferred label: Porkbun SSL bundle snapshot
Synonyms: public TLS certificate bundle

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

### certificate_chain

The vendor's `certificatechain` field carries the public certificate and intermediates in PEM format.

Preferred label: Certificate chain
Synonyms: PEM chain

### public_key

The vendor's `publickey` field carries the public key in PEM format.

Preferred label: Certificate public key
Synonyms: public TLS key

## Notes

The collector discards the TLS private key before staging.
