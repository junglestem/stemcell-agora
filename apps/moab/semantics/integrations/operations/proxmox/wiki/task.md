# task

The collector stages this data as `tasks`. One task from `raw/tasks.txt` (GET /api2/json/nodes/{node}/tasks), including active and archived tasks of any worker type.

Preferred label: Proxmox task
Synonyms: worker task, node task
Alignment: https://schema.org/Action

## Fields

### source_record

The node name followed by a colon and the first available value from `vmid`, `storage`, `upid`, or `id`, or the list position when none is present.

Preferred label: Proxmox task record key
Synonyms: collector key, staged identifier

### node

`node` supplies this projection. Node named by the task payload.

Preferred label: task node
Synonyms: task host

### type

`type` supplies this projection. Proxmox worker type.

Preferred label: worker type
Synonyms: task kind

### status

`status` supplies this projection. Result or status string when the task reports one.

Preferred label: task status
Synonyms: task result

### start_time

`starttime` supplies this projection. Task start in Unix epoch seconds.

Preferred label: task start time
Synonyms: task start

### end_time

`endtime` supplies this projection. Task end in Unix epoch seconds when supplied.

Preferred label: task end time
Synonyms: task finish

### upid

`upid` supplies this projection. Proxmox's unique process identifier for the task.

Preferred label: task UPID
Synonyms: unique process identifier
