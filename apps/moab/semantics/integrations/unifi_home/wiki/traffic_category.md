# traffic_category

One application row from the controller's per-client traffic classification read.

Preferred label: Client Application Traffic
Synonyms: Client Application Traffic read

## Fields

### source_record

Collector-assigned key for the staged `stat_dpi` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### category

Category identifier from cat in the client by_app traffic row. The projection exposes the controller code as text.

Preferred label: Traffic Category Code
Synonyms: DPI category

### application

Application identifier from app in the client by_app traffic row. The projection exposes the controller code as text.

Preferred label: Application Code
Synonyms: DPI application

### tx_bytes

Bytes transmitted for this application entry in the client traffic classification read.

Preferred label: Application TX Bytes
Synonyms: application bytes sent

### rx_bytes

Bytes received for this application entry in the client traffic classification read.

Preferred label: Application RX Bytes
Synonyms: application bytes received
