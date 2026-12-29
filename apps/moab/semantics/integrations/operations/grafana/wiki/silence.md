# silence

The collector stages this data as `grafana_silences`. One silence from GET /api/alertmanager/grafana/api/v2/silences. Every silence the token can list is stored.

Preferred label: Grafana silence
Synonyms: alert silence, muted alert

## Fields

### source_record

The silence id. One record per silence.

Preferred label: silence record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Grafana silence id.

Preferred label: silence identifier
Synonyms: silence id
Alignment: https://schema.org/identifier

### status

`status` supplies this projection. Silence state, taken from `status.state` when Grafana returns an object.

Preferred label: silence status
Synonyms: mute state

### comment

`comment` supplies this projection. Comment stored on the silence.

Preferred label: silence comment
Synonyms: mute note

### created_by

`createdBy` supplies this projection. Who created the silence.

Preferred label: silence author
Synonyms: created by

### starts_at

`startsAt` supplies this projection. When the silence starts.

Preferred label: silence start
Synonyms: mute start

### ends_at

`endsAt` supplies this projection. When the silence ends.

Preferred label: silence end
Synonyms: mute end

### matchers

`matchers` supplies this projection. Matcher name and value pairs joined as `name=value`.

Preferred label: silence matchers
Synonyms: label matchers

### airport

`airport` supplies this projection. An airport matcher when one is present, otherwise the folder title a `grafana_folder` matcher names.

Preferred label: airport name
Synonyms: silence airport, matched airport
