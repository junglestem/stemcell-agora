# alert_history

The collector stages this data as `grafana_history`. History pages are read per rule from the unix epoch until a short page. See `raw/grafana-history.txt`. The read catalog pairs timestamps and transition objects from the first two `data.values` columns and copies the page's airport onto each transition. Both state columns reference `prism.grafana.history_state` in `semantics/packs/prism-aviation.toml`. A page that does not move the window produces a failed `TruncatedHistory` record.

Preferred label: Grafana state transition
Synonyms: alert transition, alert history entry
Alignment: https://schema.org/Event

## Fields

### source_record

Rule UID, a colon, then the zero-based page number. Multiple transitions share the page key.

Preferred label: transition record key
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

### airport

`airport` supplies this projection. Airport copied from the history page, which the collector took from the rule's folder title or an explicit label. A page stored without that field takes the airport from the staged rule with the same UID.

Preferred label: airport name
Synonyms: transition airport, folder airport
