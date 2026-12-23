# node_status

The collector stages this data as `node_status`. One status response from `raw/status-node.txt` (GET /api2/json/nodes/{node}/status) for an online node.

Preferred label: Proxmox node status
Synonyms: host status, node utilization

## Fields

### source_record

The node name.

Preferred label: Proxmox node status record key
Synonyms: collector key, staged identifier

### cpu

`cpu` supplies this projection. Node CPU usage fraction.

Preferred label: node CPU usage
Synonyms: host CPU load

### uptime

`uptime` supplies this projection. Seconds the node has been running.

Preferred label: node uptime
Synonyms: host uptime

### memory_used

`memory.used` supplies this projection. Node memory used in bytes.

Preferred label: node memory used
Synonyms: used RAM

### memory_total

`memory.total` supplies this projection. Total node memory in bytes.

Preferred label: node memory capacity
Synonyms: total RAM

### swap_used

`swap.used` supplies this projection. Node swap used in bytes.

Preferred label: node swap used
Synonyms: used swap

### swap_total

`swap.total` supplies this projection. Total node swap in bytes.

Preferred label: node swap capacity
Synonyms: total swap
