# folder

The collector stages this data as `grafana_folders`. One folder from GET /api/folders in `raw/grafana-folders.txt`. The list is every folder the token can view, including folders that are not airports. Nested pages continue until a short page. A page whose folder UIDs were already seen records `invalid_response`.

Preferred label: Grafana folder
Synonyms: alert folder, dashboard folder

## Fields

### source_record

The Grafana folder UID. One record per folder.

Preferred label: folder record key
Synonyms: collector key, staged identifier

### uid

`uid` supplies this projection. Grafana folder UID.

Preferred label: folder identifier
Synonyms: folder uid
Alignment: https://schema.org/identifier

### title

`title` supplies this projection. Folder title returned by Grafana.

Preferred label: folder title
Synonyms: folder name
Alignment: https://schema.org/name

### parent_uid

`parentUid` supplies this projection. Parent folder UID when Grafana returns one. Empty for a root folder.

Preferred label: parent folder identifier
Synonyms: parent uid
Alignment: https://schema.org/identifier

### grafana_id

`id` supplies this projection. Numeric Grafana folder id when the payload includes one.

Preferred label: Grafana folder number
Synonyms: numeric folder id

### airport

`airport` supplies this projection. An explicit airport label when the folder payload carried one, otherwise the folder title.

Preferred label: airport name
Synonyms: folder airport, site label
