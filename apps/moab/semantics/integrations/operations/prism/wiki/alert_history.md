# alert_history

The collector stages this data as `grafana_history`. The collector stages history pages per rule for the last seven days (100 entries per request, up to 20 requests per rule). See `raw/grafana-history.txt`. The read catalog pairs timestamps and transition objects from the first two `data.values` columns. Both state columns reference `prism.grafana.history_state` in `semantics/packs/prism-aviation.toml`. Incomplete paging can produce a failed `TruncatedHistory` record.

Preferred label: PRISM Grafana state transition
Synonyms: alert transition, alert history entry
Alignment: https://schema.org/Event

## Fields

### source_record

Rule UID, a colon, then the zero-based page number. Multiple transitions share the page key.

Preferred label: PRISM Grafana state transition record key
Synonyms: collector key, staged identifier

### uid

`uid` supplies this projection. Rule UID recovered from the history page key.

Preferred label: transition rule identifier
Synonyms: history rule id
Alignment: https://schema.org/identifier

### timestamp_ms

`timestamp_ms` supplies this projection. Transition time in milliseconds since the Unix epoch.

Preferred label: transition timestamp
Synonyms: state change time

### previous_state

`previous` supplies this projection. The prior Grafana state recorded in the transition.

Preferred label: previous alert state
Synonyms: state before

### current_state

`current` supplies this projection. The new Grafana state recorded in the transition.

Preferred label: new alert state
Synonyms: state after
