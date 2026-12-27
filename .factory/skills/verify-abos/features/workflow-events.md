# Workflow events

## Sub-features

The read-only operational log.

## How to get to it

As the tenant owner, open Workflow events under Monitor & Manage → Logs at `/monitor/logs/application-logs/`. The link is present when the viewer is an operator and holds `logs.view`.

## Driving it

The heading is Workflow events. The page includes a Read-only callout. The table columns are When, Kind, Where, What, and Who. A wrapper `div[hx-get]` polls `every 30s`. An empty log uses the empty state heading No recent workflow events.

There is no write control. `apps/console/views.py::logs_view` rejects POST with 405. Do not copy actor addresses or summaries into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

The view shows the last 48 hours (`logs.VIEW_HOURS`). The callout says the system keeps 12 months. A poll can replace the table. Re-read the heading after a poll.
