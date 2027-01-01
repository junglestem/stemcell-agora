# device

A managed UniFi device in the integration inventory.

Preferred label: UniFi Devices
Synonyms: UniFi Devices read

## Fields

### source_record

Collector-assigned key for the staged `device` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier from the `device` row's id field, with _id as the fallback. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Name shown for the managed equipment in UniFi Devices.

Preferred label: Name
Synonyms: display name

### model

Model code reported for this managed UniFi device. This identifies the hardware model within the equipment inventory.

Preferred label: Device Model
Synonyms: equipment model

### state

Connection state of the managed UniFi device. The projection normalizes 1 to online and 0 to offline and lowercases state text.

Preferred label: Status
Synonyms: device connection state, online status
