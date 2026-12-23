# GoDaddy

Staged GoDaddy domains and DNS records for the shopper the collector credential can read. The collector calls Domains API v1 on `https://api.godaddy.com`: `GET /v1/domains`, then `GET /v1/domains/{domain}/records` for each domain. It sends `Authorization: sso-key` and `Accept: application/json`. The credential is not staged.

This pack's Mecro home is operations. A registered domain and a DNS record are defined once in `operations/terms/`. These pages name the GoDaddy payload paths and do not restate those definitions.

The collector lowercases the domain name and uses that string as the domain row's record key. One sweep is serial. It stops when the call count reaches 600 or `RateLimit-Remaining` is 0, stages what it has, and continues the same domains later. A 404 on a zone stages no records for that domain.

Preferred label: GoDaddy
Synonyms: domain registrar, GoDaddy DNS

## Outside the read catalog

The pinned `GET /v1/domains` text lists contacts, nameservers, and the transfer `authCode` as optional `includes` values. The collector sends `limit` and, when paging, `marker`. It does not send `includes`, so those fields are not requested and are not on the staged domain payload. `locked` and `privacy` are `DomainSummary` properties in `raw/list-domains.txt`. They stay on the object this collector stages, and the read catalog does not project them. `DNSRecord` in `raw/list-records.txt` carries port, priority, protocol, service, and weight. Those stay on the staged record payload and are not projected.

The pinned spec does not list GET on `/v1/domains/{domain}/records`. It documents that path as PATCH and PUT, and documents the read as `GET /v1/domains/{domain}/records/{type}/{name}` with type and name optional in the description and required in the path template. The collector calls the unfiltered path. The staged record is still a `DNSRecord`.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the matching extract under `raw/`, and the read catalog. Top-down, a field cites Schema.org where a term exists. The operations terms are referenced, not copied. These pages are drafts. Nothing here certifies an ontology version.
