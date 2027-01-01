# firmware_update

The classic controller's latest-version check.

Preferred label: Controller Update Check
Synonyms: Controller Update Check read

## Fields

### source_record

Collector-assigned key for the staged `stat_fwupdate_latest-version` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### latest

Latest version string returned by the controller's update check.

Preferred label: Latest Network Version
Synonyms: latest controller release

### download_link

Download URL returned by the controller's latest-version check.

Preferred label: Controller Download Link
Synonyms: controller download URL

### has_upgradable_controller

Boolean returned by the latest-version check indicating whether the controller can be upgraded.

Preferred label: Controller Upgrade Available
Synonyms: controller upgrade flag
