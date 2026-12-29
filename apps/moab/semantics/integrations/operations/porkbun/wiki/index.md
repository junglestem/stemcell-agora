# Porkbun

The collector calls Porkbun API v3 at `https://api.porkbun.com/api/json/v3`. It pages through `POST /domain/listAll` with `includeLabels=yes` and uses `POST /dns/retrieve/{domain}` to capture local zones. Request credentials are removed from staged payloads.

This pack's Mecro home is operations. A registered domain and a DNS record are defined once in `operations/terms/`. These pages name the Porkbun payload paths and do not restate those definitions.

A domain with `notLocal` set is staged as a domain and its zone is not requested. A zone read that returns `API_ACCESS_DISABLED` is staged as a `dns_access` row and the zone is not staged. The read catalog says each `dns_access` row is a zone whose DNS API access was disabled when collected.

Preferred label: Porkbun
Synonyms: domain registrar, Porkbun DNS

## Per-domain reads

Each completed read stages one snapshot per domain, including successful empty lists and maps. The composer exposes structured fields as JSON text and includes the domain and API access status.

| Dataset | API path | Captured fields |
| --- | --- | --- |
| `nameservers` | `/domain/getNs/{domain}` | Authoritative nameservers |
| `url_forwarding` | `/domain/getUrlForwarding/{domain}` | URL forwarding rules |
| `email_forwarding` | `/email/getForwards/{domain}` | Email forwards, limits, and DNS configuration status |
| `glue` | `/domain/getGlue/{domain}` | Glue records in both response formats |
| `dnssec` | `/dns/getDnssecRecords/{domain}` | DNSSEC records keyed by key tag |
| `ssl_bundle` | `/ssl/retrieve/{domain}` | Public certificate chain and public key |

The SSL response also contains a TLS private key, which is discarded before staging. An `API_ACCESS_DISABLED` response records the refusal on the corresponding dataset. Other endpoint failures record a failed observation. See the [Porkbun API reference](https://porkbun.com/llms-full.txt).

## Outside the read catalog

A domain payload also carries create and added dates, the TLD, security lock, WHOIS privacy, auto-renew, `apiAccess`, and `notLocal`. A DNS record also carries `id`, `prio`, and `notes`. Those stay on the staged payload and are not projected. The retrieve response also carries a Cloudflare flag on the response envelope, beside `records`. The collector stages each object from `records` and discards that envelope, so the flag is not staged.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the matching extract under `raw/`, and the read catalog. Top-down, a field cites Schema.org where a term exists. The operations terms are referenced, not copied. These pages are drafts. Nothing here certifies an ontology version.
