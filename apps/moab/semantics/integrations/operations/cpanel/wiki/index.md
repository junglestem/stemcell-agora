# cPanel

Staged cPanel domains, DNS lines, certificates, and resource usage for the one hosting account the collector token can read. The collector calls UAPI 11.140.0.0 on `https://{host}:2083/execute` with `Authorization: cpanel {user}:{token}` and GET. It calls `DomainInfo/list_domains`, `DomainInfo/domains_data` with `format=list`, `DNS/parse_zone` for each hosted domain that is not a subdomain, `SSL/list_certs`, and `ResourceUsage/get_usages`. The token is not staged.

This pack's Mecro home is operations. A DNS record is defined once in `operations/terms/dns-record.md`. These pages name the cPanel payload paths and do not restate that definition. No wider operations term already defines a hosted domain, a domain configuration, a certificate, or an account usage row, so those terms are defined on these pages.

Every record's scope account is `{user}@{host}`. A payload `user` that names a different account fails the poll. A zone the account does not serve becomes a failed `dns_zone` record. That marker is excluded from the read catalog. The rest of the account is still staged.

Preferred label: cPanel
Synonyms: cPanel hosting, hosting account

## Outside the read catalog

`DomainInfo/list_domains` also returns `is_temporary`. The collector sends no `hide_temporary_domains` parameter, so temporary names stay in the lists, and it does not copy `is_temporary` onto the hosted-domain row. Subdomains are hosted-domain rows. The collector does not request a zone for a subdomain.

`DNS/parse_zone` returns record, control, and comment lines. The collector stages every line as `dns_record`. The read model yields a catalog row only when `type` is `record` and `record_type` is a string.

A certificate object keeps `friendly_name`, `not_before`, `is_self_signed`, and the other pinned `list_certs` properties. The read model projects one row per configured domain and does not project those properties. A usage object keeps `description`, `formatter`, `url`, and `error`. The read catalog does not project them.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the matching extract under `raw/`, and the read catalog. Top-down, a field cites Schema.org where a term exists. The operations term is referenced, not copied. These pages are drafts. Nothing here certifies an ontology version.
