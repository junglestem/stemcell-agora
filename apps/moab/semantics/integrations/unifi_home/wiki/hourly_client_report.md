# hourly_client_report

A hourly traffic report bucket for the client scope.

Preferred label: Hourly Client Traffic
Synonyms: Hourly Client Traffic read

## Fields

### source_record

Collector-assigned key for the staged `stat_report_hourly.user` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### time

Timestamp in milliseconds for the hourly client traffic bucket.

Preferred label: Traffic Bucket Time
Synonyms: report timestamp

### bytes

Total bytes of client activity reported in this hourly bucket.

Preferred label: Traffic Bytes
Synonyms: total data usage

### tx_bytes

Bytes transmitted as reported for the hourly client traffic bucket.

Preferred label: TX Bytes
Synonyms: transmitted traffic bytes

### rx_bytes

Bytes received as reported for the hourly client traffic bucket.

Preferred label: RX Bytes
Synonyms: received traffic bytes
