# dashboard_body

The collector stages this data as `grafana_dashboard`. One dashboard document from GET /api/dashboards/uid/{uid}. The body is a separate dataset from the search hit so both can be stored for the same UID.

Preferred label: Grafana dashboard body
Synonyms: dashboard document, board document

## Fields

### source_record

The dashboard UID. One body per dashboard.

Preferred label: dashboard body record key
Synonyms: collector key, staged identifier

### uid

`uid` supplies this projection. UID inside the dashboard document, or the requested UID when the document omits one.

Preferred label: document identifier
Synonyms: body uid
Alignment: https://schema.org/identifier

### title

`title` supplies this projection. Title inside the dashboard document.

Preferred label: document title
Synonyms: body title
Alignment: https://schema.org/name

### folder_uid

`folderUid` supplies this projection. Folder UID from the dashboard meta.

Preferred label: document folder identifier
Synonyms: meta folder uid
Alignment: https://schema.org/identifier

### version

`version` supplies this projection. Integer dashboard version when the document includes one.

Preferred label: document version
Synonyms: dashboard version

### airport

`airport` supplies this projection. Folder title from the dashboard meta.

Preferred label: airport name
Synonyms: document airport, folder airport
