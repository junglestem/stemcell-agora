# five_minute_client_report

A five-minute traffic report bucket for the client scope.

Preferred label: Five-Minute Client Traffic
Synonyms: Five-Minute Client Traffic read

## Fields

### source_record

Collector-assigned key for the staged `stat_report_5minutes.user` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### time

Timestamp in milliseconds for the five-minute client traffic bucket.

Preferred label: Traffic Bucket Time
Synonyms: report timestamp

### bytes

Total bytes of client activity reported in this five-minute bucket.

Preferred label: Traffic Bytes
Synonyms: total data usage

### tx_bytes

Bytes transmitted as reported for the five-minute client traffic bucket.

Preferred label: TX Bytes
Synonyms: transmitted traffic bytes

### rx_bytes

Bytes received as reported for the five-minute client traffic bucket.

Preferred label: RX Bytes
Synonyms: received traffic bytes
