# alert_instance

The collector stages this data as `grafana_alerts`. One firing or recent alert instance from GET /api/alertmanager/grafana/api/v2/alerts. Every instance the token can list is stored.

Preferred label: Grafana alert instance
Synonyms: firing alert, alert fingerprint

## Fields

### source_record

The alert fingerprint. One record per instance.

Preferred label: instance record key
Synonyms: collector key, staged identifier

### fingerprint

`fingerprint` supplies this projection. Alertmanager fingerprint of the instance.

Preferred label: alert fingerprint
Synonyms: instance fingerprint
Alignment: https://schema.org/identifier

### status

`status` supplies this projection. Instance state, taken from `status.state` when Grafana returns an object.

Preferred label: instance status
Synonyms: firing state

### starts_at

`startsAt` supplies this projection. When the instance started.

Preferred label: instance start
Synonyms: firing start

### ends_at

`endsAt` supplies this projection. When the instance ended.

Preferred label: instance end
Synonyms: firing end

### airport

`airport` supplies this projection. An airport label on the instance, otherwise the folder title a `grafana_folder` label names.

Preferred label: airport name
Synonyms: instance airport, firing airport
