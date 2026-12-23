# task

The collector stages this data as `tasks`. One task from `raw/tasks.txt` (GET /api2/json/nodes/{node}/tasks), limited to the backup type and collection window described in the index.

Preferred label: Proxmox backup task
Synonyms: vzdump task, backup job
Alignment: https://schema.org/Action

## Fields

### source_record

The node name followed by a colon and the first available value from `vmid`, `storage`, `upid`, or `id`, or the list position when none is present.

Preferred label: Proxmox backup task record key
Synonyms: collector key, staged identifier

### node

`node` supplies this projection. Node named by the task payload.

Preferred label: backup node
Synonyms: task host

### type

`type` supplies this projection. Proxmox worker type. The poller requests vzdump.

Preferred label: backup task type
Synonyms: worker type

### status

`status` supplies this projection. Result or status string when the task reports one.

Preferred label: backup status
Synonyms: task result

### start_time

`starttime` supplies this projection. Task start in Unix epoch seconds.

Preferred label: backup start time
Synonyms: task start

### end_time

`endtime` supplies this projection. Task end in Unix epoch seconds when supplied.

Preferred label: backup end time
Synonyms: task finish
