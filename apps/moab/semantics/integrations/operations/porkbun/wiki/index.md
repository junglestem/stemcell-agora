# Porkbun

Staged Porkbun domains and DNS records for the account the collector key can read. The collector calls Porkbun API v3 at `https://api.porkbun.com/api/json/v3`: `POST /domain/listAll`, then `POST /dns/retrieve/{domain}` for each domain that is not external. The key pair is in the JSON body and is removed from every staged domain payload.

This pack's Mecro home is operations. A registered domain and a DNS record are defined once in `operations/terms/`. These pages name the Porkbun payload paths and do not restate those definitions.

A domain with `notLocal` set is staged as a domain and its zone is not requested. A zone read that returns `API_ACCESS_DISABLED` is staged as a `dns_access` row and the zone is not staged. The read catalog says each `dns_access` row is a zone whose DNS API access was disabled when collected.

Preferred label: Porkbun
Synonyms: domain registrar, Porkbun DNS

## Outside the read catalog

A domain payload also carries create and added dates, the TLD, security lock, WHOIS privacy, auto-renew, `apiAccess`, and `notLocal`. A DNS record also carries `id`, `prio`, and `notes`. Those stay on the staged payload and are not projected. Labels are an optional vendor field. The pinned `domain-list-all.txt` says they are returned only with `includeLabels=yes`. The collector sends the key pair and `start`, and does not send `includeLabels`, so labels are outside this request. The retrieve response also carries a Cloudflare flag on the response envelope, beside `records`. The collector stages each object from `records` and discards that envelope, so the flag is not staged.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the matching extract under `raw/`, and the read catalog. Top-down, a field cites Schema.org where a term exists. The operations terms are referenced, not copied. These pages are drafts. Nothing here certifies an ontology version.
