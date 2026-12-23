# settings

The Node-RED runtime settings. The collector stores one row, with record key `settings`. The payload is the JSON object from `raw/settings.txt` (`GET /settings`). The pinned page says the object contains `httpNodeRoot`, `version`, and `user` when authentication is enabled.

Preferred label: runtime settings
Synonyms: editor settings, instance settings

## Fields

### source_record

The collector's record key for this single object: the literal `settings`. The read catalog adds this key beside the payload.

Preferred label: settings record key
Synonyms: staged settings key, singleton key

### version

The Node-RED runtime version. Bottom-up, it is the payload field `version` in `raw/settings.txt`. The pinned page describes it as the Node-RED runtime version. The example shows `0.X.Y`. The collector stores whatever the instance returns. Top-down, that string is the schema.org softwareVersion (https://schema.org/softwareVersion).

Preferred label: runtime version
Synonyms: Node-RED version, software version
Alignment: https://schema.org/softwareVersion

### http_node_root

The root path of HTTP nodes. Bottom-up, it is the payload field `httpNodeRoot` in `raw/settings.txt`. The pinned page describes `httpNodeRoot` as that root path. The read catalog projects it as `http_node_root`. This field cites no standard term.

Preferred label: HTTP node root
Synonyms: http node path, node root

## Notes

`user` is present only when authentication is enabled. It stays on the stored object and is not projected.
