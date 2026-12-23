# flow_node

One node in the active flow configuration. The collector stages each object in the v2 `flows` array from `raw/flows.txt` (`GET /flows` with `Node-RED-API-Version: v2`). The record key is the node's `id` when it has one, otherwise the index in the array. The pinned v2 example is one tab object with `type`, `id`, and `label`.

Preferred label: flow node
Synonyms: flow object, canvas node

## Fields

### source_record

The collector's record key: the node's `id` when the object has one, otherwise the index. The read catalog adds this key beside the payload.

Preferred label: node record key
Synonyms: staged node key, node id key

### id

The node's id. Bottom-up, it is the payload field `id` in `raw/flows.txt`. The pinned example shows `396c2376.c693dc`. The collector copies `id` when the object has it. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: node identifier
Synonyms: node id, flow object id
Alignment: https://schema.org/identifier

### type

The node's type. Bottom-up, it is the payload field `type` in `raw/flows.txt`. The pinned example shows `tab`. The collector copies `type` when the object has it. This field cites no standard term.

Preferred label: node type
Synonyms: object type, node kind

### name

The node's name, when the object has one. Bottom-up, the read catalog projects the payload key `name`. The pinned v2 example does not include `name`. The collector copies `name` when the object has that key. This field cites no standard term.

Preferred label: node name
Synonyms: node title, object name

### label

The sheet label, when the object has one. Bottom-up, the read catalog projects the payload key `label`. The pinned example's tab uses `label`, shown as `Sheet 1`. The collector's structural copy does not include `label`, so the staged object has no `label` key. Top-down, the example's label is the schema.org name (https://schema.org/name).

Preferred label: sheet label
Synonyms: tab label, flow label
Alignment: https://schema.org/name

### flow

The flow this node sits on, when the object has a `z`. Bottom-up, the read catalog projects `flow` from the payload key `z`. The pinned v2 example does not include `z`. The collector copies `z` when the object has that key. This field cites no standard term.

Preferred label: parent flow
Synonyms: tab id, flow id

### disabled

Whether the node is disabled, when the object has a boolean `disabled`. Bottom-up, the read catalog projects `disabled` as a boolean. The pinned v2 example does not include `disabled`. The collector copies `disabled` when the object has that key. A value that is not a boolean is empty. This field cites no standard term.

Preferred label: node disabled
Synonyms: disabled flag, node off

## Notes

`x`, `y`, and `wires` stay on the staged node and are not projected. A `credentials` key becomes `{"present": true}` when it holds a value, or null when it is empty. The secret itself is not staged.
