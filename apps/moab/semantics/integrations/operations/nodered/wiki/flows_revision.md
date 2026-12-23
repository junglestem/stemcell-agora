# flows_revision

The current revision identifier of the active flows. The collector stores one row, with record key `rev`, when the v2 `GET /flows` object has a `rev`. The payload is `{"rev": rev}` taken from `raw/flows.txt`. A response with no `rev` adds no revision row.

Preferred label: flow revision
Synonyms: flows rev, configuration revision

## Fields

### source_record

The collector's record key for this single object: the literal `rev`. The read catalog adds this key beside the payload.

Preferred label: revision record key
Synonyms: staged revision key, singleton key

### revision

The revision identifier Node-RED returned. Bottom-up, it is the `rev` property of the v2 flow response in `raw/flows.txt`. The pinned page describes the v2 object as including the current revision identifier of the flows. The example is `abc-123`. The read catalog projects `rev` as `revision`. Top-down, that string is the schema.org identifier (https://schema.org/identifier).

Preferred label: revision identifier
Synonyms: flow rev, revision id
Alignment: https://schema.org/identifier

## Notes

The collector requests v2. A v1 body is an array and has no `rev`, so it stages nodes and no revision row.
