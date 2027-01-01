# rogue_access_point

An access point detected by the controller's rogue AP read.

Preferred label: Rogue Access Point
Synonyms: Rogue Access Point read

## Fields

### source_record

Collector-assigned key for the staged `stat_rogueap` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### ssid

The detected access point's broadcast name, staged as essid.

Preferred label: WiFi
Synonyms: rogue SSID, detected broadcast

### channel

Channel number supplied for the detected access point. Band and channel width are separate console details.

Preferred label: Channel
Synonyms: detected channel
