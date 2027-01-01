# daily_access_point_report

A daily traffic report bucket for the access point scope.

Preferred label: Daily Access Point Traffic
Synonyms: Daily Access Point Traffic read

## Fields

### source_record

Collector-assigned key for the staged `stat_report_daily.ap` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### time

Timestamp in milliseconds for the daily access point traffic bucket.

Preferred label: Traffic Bucket Time
Synonyms: report timestamp

### bytes

Total bytes of AP traffic reported in this daily bucket.

Preferred label: Traffic Bytes
Synonyms: total data usage

### tx_bytes

Bytes transmitted as reported for the daily access point traffic bucket.

Preferred label: TX Bytes
Synonyms: transmitted traffic bytes

### rx_bytes

Bytes received as reported for the daily access point traffic bucket.

Preferred label: RX Bytes
Synonyms: received traffic bytes
