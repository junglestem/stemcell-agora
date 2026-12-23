# flows_state

The runtime state of the flows. The collector stores one row, with record key `state`, when `GET /flows/state` returns 200. The payload is the JSON object from `raw/flows-state.txt`. The pinned page says this read is available only when `runtimeState` is `enabled: true` in `settings.js`. A 404 stages no row.

Preferred label: flow runtime state
Synonyms: flows state, runtime state

## Fields

### source_record

The collector's record key for this single object: the literal `state`. The read catalog adds this key beside the payload.

Preferred label: state record key
Synonyms: staged state key, singleton key

### state

Whether the flows are started or stopped. Bottom-up, it is the payload field `state` in `raw/flows-state.txt`. The pinned page says the value can be `start` or `stop`. The example is `stop`. This field cites no standard term.

Preferred label: flow state
Synonyms: start or stop, runtime state value

## Notes

A 404, which the pinned page does not list, stages no row. Any other non-200 fails the poll.
