# wireless_network

A configured WiFi broadcast from the controller's WLAN configuration.

Preferred label: WiFi
Synonyms: WiFi read

## Fields

### source_record

Collector-assigned key for the staged `rest_wlanconf` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### id

Identifier staged at `_id` on the `rest_wlanconf` row. It has no separate label in the supplied console views.

Preferred label: Controller Record ID
Synonyms: controller identifier

### name

Name of the WiFi broadcast (SSID) in the WLAN configuration.

Preferred label: WiFi
Synonyms: SSID, broadcast name

### enabled

Boolean enabled flag reported for the WiFi broadcast.

Preferred label: Enabled
Synonyms: enable flag
