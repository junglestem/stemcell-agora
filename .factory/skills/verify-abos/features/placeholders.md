# Placeholder pages

## Sub-features

Sidebar leaves whose view is `apps/console/views.py::placeholder`.

## How to get to it

As the tenant owner, open each of these:

- Programs at `/monitor/programs/`
- Tasks at `/monitor/tasks/`
- Reports at `/monitor/reports/`
- Tags at `/monitor/telemetry/tags/` (Canopy visibility)
- Workflows at `/configure/automations/workflows/` (operator visibility)
- Rules at `/configure/automations/rules/` (operator visibility)

## Driving it

`console/placeholder.html` renders an `h1` of the route title and the sentence Not built yet. There is no form, table, or empty-state component.

Confirm the heading matches the sidebar label and that the only body text is Not built yet. Do not look for product controls. A page that renders a real control has left this file and needs its own map.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Named control rules are inapplicable while the body stays Not built yet.

## Gotchas

Tags returns 404 when Canopy is not reachable. Workflows and Rules return 404 for a viewer who is not a tenant owner or tenant admin. Those 404s are the visibility gate, not a removed route. Programs, Tasks, and Reports have no visibility argument.
