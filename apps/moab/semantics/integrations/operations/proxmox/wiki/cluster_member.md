# cluster_member

The collector stages this data as `cluster_status`. One entry from `raw/status.txt` (GET /api2/json/cluster/status), including the cluster summary itself.

Preferred label: Proxmox cluster status entry
Synonyms: cluster member, PVE cluster entry

## Fields

### source_record

Zero-based position in the response, a colon, then the entry name or the position if the name is absent.

Preferred label: Proxmox cluster status entry record key
Synonyms: collector key, staged identifier

### name

`name` supplies this projection. Name supplied by Proxmox for the status entry.

Preferred label: cluster entry name
Synonyms: member name
Alignment: https://schema.org/name

### type

`type` supplies this projection. Entry kind, such as cluster or node.

Preferred label: cluster entry type
Synonyms: member kind

### online

`online` supplies this projection. Integer online flag on node entries when supplied.

Preferred label: node online flag
Synonyms: cluster member availability
