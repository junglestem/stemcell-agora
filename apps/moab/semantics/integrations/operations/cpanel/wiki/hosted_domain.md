# hosted_domain

One domain name the cPanel account serves. The collector builds this row from `raw/list-domains.txt` (`GET /DomainInfo/list_domains`). It is not a vendor object. Each string in `main_domain`, `addon_domains`, `sub_domains`, or `parked_domains` becomes one row. The collector's `kind` is `main`, `addon`, `subdomain`, or `parked`, in that order. The record key is the domain name, lowercased. Duplicate names are stored once.

Preferred label: hosted domain
Synonyms: cPanel domain, account domain

## Fields

### source_record

The collector's record key: the domain name, lowercased. The read catalog adds this key beside the payload. It is not a field in `raw/list-domains.txt`.

Preferred label: hosted domain key
Synonyms: staged domain key, domain row key

### name

The domain name as cPanel listed it. Bottom-up, it is the string from `main_domain`, `addon_domains`, `sub_domains`, or `parked_domains` in `raw/list-domains.txt`. The collector stores that string as `name` and lowercases only the record key. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: domain name
Synonyms: hostname, hosted name
Alignment: https://schema.org/name

### kind

Which list the name came from. Bottom-up, the collector sets `kind` to `main`, `addon`, `subdomain`, or `parked`. The pinned arrays are `main_domain`, `addon_domains`, `sub_domains`, and `parked_domains`. This field cites no standard term.

Preferred label: domain kind
Synonyms: domain role, list kind

## Notes

The collector does not send `hide_temporary_domains`. The pinned default returns temporary domains with the others. `is_temporary` is not copied onto this row.
