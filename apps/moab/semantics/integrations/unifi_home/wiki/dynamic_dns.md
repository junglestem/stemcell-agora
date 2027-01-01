# dynamic_dns

A configured Dynamic DNS entry from the controller.

Preferred label: Dynamic DNS Entry
Synonyms: Dynamic DNS Entry read

## Fields

### source_record

Collector-assigned key for the staged `rest_dynamicdns` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `rest_dynamicdns` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### service

Service string stored on the classic Dynamic DNS configuration record.

Preferred label: Dynamic DNS Service
Synonyms: DDNS provider
