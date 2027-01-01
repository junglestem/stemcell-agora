# client

A client in the integration client inventory.

Preferred label: Client Devices
Synonyms: Client Devices read

## Fields

### source_record

Collector-assigned key for the staged `client` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier from the `client` row's id field, with _id as the fallback. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Name of the client device when supplied. Client Devices uses Name for this column.

Preferred label: Name
Synonyms: display name

### is_wired

Wired or Wireless in the Client Devices connection filter. The staged flag is true for a wired client and false for a wireless client when reported.

Preferred label: Connection
Synonyms: wired client, wireless client

### is_guest

Boolean recorded for the client. True marks a guest client when the controller supplies the flag.

Preferred label: Guest Client
Synonyms: guest flag
