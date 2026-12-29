# dashboard

The collector stages this data as `grafana_dashboards`. One search hit from GET /api/search?type=dash-db. Every dashboard the token can search is stored. The search row is recorded before the dashboard body is fetched.

Preferred label: Grafana dashboard
Synonyms: dashboard listing, board listing

## Fields

### source_record

The dashboard UID. One record per dashboard.

Preferred label: dashboard record key
Synonyms: collector key, staged identifier

### uid

`uid` supplies this projection. Grafana dashboard UID.

Preferred label: dashboard identifier
Synonyms: dashboard uid
Alignment: https://schema.org/identifier

### title

`title` supplies this projection. Dashboard title from the search hit.

Preferred label: dashboard title
Synonyms: board title
Alignment: https://schema.org/name

### folder_uid

`folderUid` supplies this projection. Folder UID on the search hit.

Preferred label: dashboard folder identifier
Synonyms: parent folder uid
Alignment: https://schema.org/identifier

### folder_title

`folderTitle` supplies this projection. Folder title on the search hit.

Preferred label: dashboard folder title
Synonyms: parent folder name
Alignment: https://schema.org/name

### url

`url` supplies this projection. Path Grafana returned for the dashboard.

Preferred label: dashboard path
Synonyms: board path

### airport

`airport` supplies this projection. Folder title on the search hit.

Preferred label: airport name
Synonyms: dashboard airport, folder airport
