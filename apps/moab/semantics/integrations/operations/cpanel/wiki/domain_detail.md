# domain_detail

One domain's hosting configuration. The collector stages each object from `raw/domains-data.txt` (`GET /DomainInfo/domains_data` with `format=list`). The record key is the lowercased `domain`, a colon, and the object's index, or the index alone when `domain` is blank. The pinned page says the function reads `/var/cpanel/userdata` and the output may omit returns the document lists.

Preferred label: domain configuration
Synonyms: hosting configuration, domain userdata

## Fields

### source_record

The collector's record key: `{domain}:{index}` when `domain` is a non-empty string, otherwise the index. The read catalog adds this key beside the payload.

Preferred label: domain configuration key
Synonyms: staged detail key, userdata key

### domain

The domain's name on this configuration object. Bottom-up, it is the payload field `domain` in `raw/domains-data.txt`. The pinned `Contents` and `MainDomainContents` schemas describe it as the domain's name. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: configured domain name
Synonyms: userdata domain, domain string
Alignment: https://schema.org/name

### domain_type

The read catalog projects `domain_type` from the payload key `domain_type`. The pinned `Contents` schema names the kind `type`. Its prose says `parked_domain` and its machine-readable enum says `parked_domains`. Both also list `addon_domain` and `sub_domain`. `MainDomainContents` names `type` and says `main_domain` is the only value. The pinned schemas do not list `domain_type`. This field cites no standard term.

Preferred label: catalog domain type
Synonyms: projected domain kind, domain type field

## Notes

`documentroot`, `servername`, `serveralias`, `ip`, `user`, and the other pinned configuration properties stay on the stored object and are not projected. A failed `domains_data` call stages one failed row and does not drop the rest of the account.
