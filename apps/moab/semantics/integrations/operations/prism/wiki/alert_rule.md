# alert_rule

The collector stages this data as `grafana_rules`. The ruler payload is a filtered folder-to-groups map. The read catalog expands each matching rule to its `grafana_alert` object. On ruler 403 or 404, the collector reads the provisioning endpoint and stages its filtered array, which the catalog expands directly. See `raw/grafana-ruler.txt` and `raw/grafana-provisioning.txt`.

Preferred label: PRISM Grafana rule
Synonyms: alert definition, Grafana rule

## Fields

### source_record

The branch of the collector used for the rules envelope, `ruler` or `provisioning`. Multiple rule projections share it.

Preferred label: PRISM Grafana rule record key
Synonyms: collector key, staged identifier

### uid

`uid` supplies this projection. Grafana UID of the rule.

Preferred label: rule identifier
Synonyms: alert rule id
Alignment: https://schema.org/identifier

### title

`title` supplies this projection. Rule title from the selected rule object.

Preferred label: rule title
Synonyms: alert title
Alignment: https://schema.org/name

### condition

`condition` supplies this projection. Reference to the query or expression that determines rule evaluation.

Preferred label: rule condition
Synonyms: condition reference
