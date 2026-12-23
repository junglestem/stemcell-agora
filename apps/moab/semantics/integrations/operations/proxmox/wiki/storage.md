# storage

The collector stages this data as `storage`. One storage status entry from `raw/storage.txt` (GET /api2/json/nodes/{node}/storage).

Preferred label: Proxmox storage entry
Synonyms: node storage, storage pool status

## Fields

### source_record

The node name followed by a colon and the first available value from `vmid`, `storage`, `upid`, or `id`, or the list position when none is present.

Preferred label: Proxmox storage entry record key
Synonyms: collector key, staged identifier

### storage

`storage` supplies this projection. Proxmox storage identifier.

Preferred label: storage identifier
Synonyms: storage name
Alignment: https://schema.org/identifier

### type

`type` supplies this projection. Storage backend type.

Preferred label: storage type
Synonyms: backend kind

### used

`used` supplies this projection. Used space in bytes.

Preferred label: storage bytes used
Synonyms: used space

### total

`total` supplies this projection. Total capacity in bytes.

Preferred label: storage capacity
Synonyms: total space

### avail

`avail` supplies this projection. Available space in bytes.

Preferred label: available storage
Synonyms: free space
