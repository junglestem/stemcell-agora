# container

The collector stages this data as `lxc`. One guest list entry from `raw/lxc.txt` (GET /api2/json/nodes/{node}/lxc). Templates are included. The template flag stays on the payload.

Preferred label: Proxmox container
Synonyms: LXC guest, Linux container

## Fields

### source_record

The node name followed by a colon and the first available value from `vmid`, `storage`, `upid`, or `id`, or the list position when none is present.

Preferred label: Proxmox container record key
Synonyms: collector key, staged identifier

### vmid

`vmid` supplies this projection. Numeric Proxmox guest identifier.

Preferred label: guest identifier
Synonyms: virtual guest id
Alignment: https://schema.org/identifier

### name

`name` supplies this projection. Name of the guest when provided.

Preferred label: guest name
Synonyms: guest label
Alignment: https://schema.org/name

### status

`status` supplies this projection. Reported guest state such as running or stopped.

Preferred label: guest state
Synonyms: guest status

### cpu

`cpu` supplies this projection. Guest CPU usage fraction when reported.

Preferred label: guest CPU usage
Synonyms: guest CPU load

### mem

`mem` supplies this projection. Current memory use in bytes when reported.

Preferred label: guest memory used
Synonyms: guest RAM usage

### maxmem

`maxmem` supplies this projection. Configured maximum memory in bytes when reported.

Preferred label: guest memory limit
Synonyms: guest RAM capacity
