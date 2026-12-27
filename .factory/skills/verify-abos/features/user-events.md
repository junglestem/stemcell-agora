# User events

## Sub-features

The append-only access and administration record.

## How to get to it

As the tenant owner, open User events under Monitor & Manage → Logs at `/monitor/logs/audit/`. The link is present when the viewer is an operator and holds `identity.view` at the root.

## Driving it

The heading is `User events: ` plus the tenant name. The note says Append-only. Newest first. The table columns are When, Action, By, Person, Role, and Where. A wrapper `div[hx-get]` polls `every 30s`. An empty record uses the empty state heading No user events.

Do not copy names, addresses, or action detail into evidence. Do not screenshot rows.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders. A `cross-tenant` badge, when present, is history text in `console/audit.html`, not a control.

## Gotchas

`apps/console/views.py::tenant_audit` is read-only. The heading includes the tenant name. Leave that name out of evidence.
