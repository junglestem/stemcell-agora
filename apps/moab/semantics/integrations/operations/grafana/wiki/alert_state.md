# alert_state

The collector stages this data as `grafana_states`. The Prometheus-compatible rules response from `raw/grafana-states.txt` is staged in full. The catalog expands `data.groups[].rules[]`. The `state` and `health` projections reference `prism.grafana.rule_state` and `prism.grafana.rule_health` in `semantics/packs/prism-aviation.toml`.

Preferred label: Grafana rule state
Synonyms: current alert state, rule evaluation state

## Fields

### source_record

The envelope key `prometheus`, shared across the expanded rules.

Preferred label: state record key
Synonyms: collector key, staged identifier

### uid

`uid` supplies this projection. Grafana UID on the rule state.

Preferred label: state rule identifier
Synonyms: evaluated rule id
Alignment: https://schema.org/identifier

### name

`name` supplies this projection. Name on the rule state.

Preferred label: state rule name
Synonyms: evaluated rule name
Alignment: https://schema.org/name

### group

`group` supplies this projection. Name copied from the enclosing rule group.

Preferred label: rule group name
Synonyms: evaluation group

### folder_uid

`folder_uid` supplies this projection. Folder UID from the rule or its group when present.

Preferred label: state folder identifier
Synonyms: Grafana folder id
Alignment: https://schema.org/identifier

### state

`state` supplies this projection. Grafana evaluation state as reported on the rule.

Preferred label: rule state
Synonyms: alert state

### health

`health` supplies this projection. Health of the latest evaluation.

Preferred label: rule health
Synonyms: evaluation health

### last_evaluation

`lastEvaluation` supplies this projection. When Grafana last evaluated the rule.

Preferred label: last evaluation time
Synonyms: evaluation timestamp

### airport

`airport` supplies this projection. Folder title for the rule, unless a label names the airport.

Preferred label: airport name
Synonyms: state airport, folder airport
