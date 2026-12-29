# annotation

The collector stages this data as `grafana_annotations`. One annotation from GET /api/annotations, walked from the unix epoch by shrinking the `to` window until a short page. A full page that does not move the window records a failed `TruncatedAnnotations`.

Preferred label: Grafana annotation
Synonyms: dashboard note, chart annotation

## Fields

### source_record

The annotation id. One record per annotation.

Preferred label: annotation record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Grafana annotation id.

Preferred label: annotation identifier
Synonyms: annotation id
Alignment: https://schema.org/identifier

### text

`text` supplies this projection. Annotation text.

Preferred label: annotation text
Synonyms: note text

### dashboard_uid

`dashboardUID` supplies this projection. Dashboard the annotation is attached to.

Preferred label: annotation dashboard
Synonyms: dashboard uid

### time

`time` supplies this projection. Annotation time in milliseconds since the Unix epoch.

Preferred label: annotation time
Synonyms: note time

### tags

`tags` supplies this projection. Annotation tags joined into one string.

Preferred label: annotation tags
Synonyms: note tags

### airport

`airport` supplies this projection. Folder title of the dashboard the annotation is attached to.

Preferred label: airport name
Synonyms: annotation airport, dashboard airport
