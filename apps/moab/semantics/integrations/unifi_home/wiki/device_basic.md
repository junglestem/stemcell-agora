# device_basic

A managed device in the classic controller's basic inventory.

Preferred label: UniFi Devices Basic Inventory
Synonyms: UniFi Devices Basic Inventory read

## Fields

### source_record

Collector-assigned key for the staged `stat_device-basic` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

MAC address from the basic inventory row, used as the managed device identifier.

Preferred label: Device MAC Address
Synonyms: managed device MAC

### name

Name of the managed equipment in the basic inventory.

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

### type

Raw equipment type code from the controller's basic inventory, such as uap for an AP. Type distinguishes managed equipment classes such as gateway, switch, and AP.

Preferred label: Type
Synonyms: equipment type, device class
