# alert_rule

The collector stages this data as `grafana_rules`. The ruler payload is the full folder-to-groups map from `raw/grafana-ruler.txt`. The read catalog expands each rule to its `grafana_alert` object. On ruler 403 or 404, the collector reads the provisioning endpoint and stages that array, which the catalog expands directly. See `raw/grafana-provisioning.txt`. Every group is staged.

Preferred label: Grafana alert rule
Synonyms: alert definition, rule definition

## Fields

### source_record

The branch of the collector used for the rules envelope, `ruler` or `provisioning`. Multiple rule projections share it.

Preferred label: rule record key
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

### airport

`airport` supplies this projection. Folder title for the rule's folder, unless a label names the airport. The rule title is used only when the folder title is empty.

Preferred label: airport name
Synonyms: rule airport, folder airport
