# Business events

## Sub-features

Order, inventory, and integration-health events for sites the viewer can read.

## How to get to it

Open Business events under Health & Events at `/health/business-events/`. The link is present when Canopy is reachable or the viewer can see sites.

## Driving it

The heading is Business events. `section.stat-table` has an Events `h2`. The date control is `select#event-range[name=range]`. It submits its GET form on change. Do not change it. The strip refreshes from `div[hx-get]` on `every 30s`.

Read the heading and the three stat labels Events, Open, and Cleared. An empty panel uses one of these empty headings: Events unavailable, No site subscriptions., or No recent events. Do not copy event titles into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). This page is the E15/E16 stat strip over a table card. Compare the empty state with E18 when it renders.

## Gotchas

`POST /account/subscriptions/` is not on this page. Do not post it. Changing `#event-range` reloads the list. Leave the selected range as you found it.
