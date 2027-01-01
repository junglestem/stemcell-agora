# user

A saved client device from the controller's `list_user` endpoint. This list can include offline devices, like the Known Client Devices list (`stat_alluser`). The `client` inventory shows live client devices. The `signed_in_account` row identifies the account used for the collector's controller session.

Preferred label: Saved Client Devices
Synonyms: Saved Client Devices read

## Fields

### source_record

Collector-assigned key for the staged `list_user` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `list_user` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Saved name of the client device when supplied.

Preferred label: Name
Synonyms: display name

### hostname

Host name stored for the client device when supplied.

Preferred label: Hostname
Synonyms: host name
