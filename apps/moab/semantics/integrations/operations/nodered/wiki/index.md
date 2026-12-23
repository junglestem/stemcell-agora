# Node-RED

Staged Node-RED settings, flow nodes, the flow revision, the runtime state, and diagnostics for the instance the collector password can read. The collector calls the admin HTTP API on the configured URL over HTTPS. It exchanges the password for a bearer token, sends `Authorization: Bearer`, and does not stage the token. `GET /flows` sends `Node-RED-API-Version: v2`. `GET /flows/state` and `GET /diagnostics` are optional: a 404 stages no row for that dataset, and any other non-200 fails the poll. The newest 12 snapshots of each dataset are kept.

This pack's Mecro home is operations. No wider operations term already defines a runtime setting, a flow node, a flow revision, a runtime state, or a diagnostics report, so those terms are defined on these pages.

Preferred label: Node-RED
Synonyms: flow runtime, Node-RED editor

## Outside the read catalog

The settings object also carries `user` when authentication is enabled. The collector stores it and the read catalog does not project it.

A v2 flow response carries `rev` and `flows`. The collector stores `{rev}` only when `rev` is present. Each node is reduced to `id`, `type`, `z`, `name`, `x`, `y`, `wires`, and `disabled` when the object has those keys. A `credentials` key is replaced with a presence marker, and the secret is dropped. `x`, `y`, `wires`, and that marker stay on the staged node and are not projected. The pinned v2 example's tab uses `label`. The collector's copy does not include `label`.

The diagnostics object also carries `intl`, `modules`, memory figures, and the settings echo. Those stay on the payload and are not projected.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the matching extract under `raw/`, and the read catalog. Top-down, a field cites Schema.org where a term exists. These pages are drafts. Nothing here certifies an ontology version.
