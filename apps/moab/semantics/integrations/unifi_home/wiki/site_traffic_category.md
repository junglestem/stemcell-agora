# site_traffic_category

One application row from the controller's site traffic classification read.

Preferred label: Site Application Traffic
Synonyms: Site Application Traffic read

## Fields

### source_record

Collector-assigned key for the staged `stat_sitedpi` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### category

Category identifier from cat in the site by_app traffic row. The projection exposes the controller code as text.

Preferred label: Traffic Category Code
Synonyms: DPI category

### application

Application identifier from app in the site by_app traffic row. The projection exposes the controller code as text.

Preferred label: Application Code
Synonyms: DPI application

### tx_bytes

Bytes transmitted for this application entry in the site traffic classification read.

Preferred label: Application TX Bytes
Synonyms: application bytes sent

### rx_bytes

Bytes received for this application entry in the site traffic classification read.

Preferred label: Application RX Bytes
Synonyms: application bytes received
