# DNS record

One record in the DNS zone of a domain name: a name, a type, a value, and a time to live. The name's form is the vendor's. GoDaddy stores the value on `data` and documents `ttl` as an integer. Porkbun stores the value on `content` and documents `ttl` as a string of seconds. cPanel's parsed zone line stores the type on `record_type`, the owner on `dname_b64`, and the content on `data_b64`, and documents `ttl` as an integer. Those keys stay in the Micro packs.

Preferred label: DNS record
Synonyms: resource record, zone entry

Draft. This page is the one definition of the term. Nothing here certifies an ontology version.
