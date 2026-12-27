# Metrics

## Sub-features

Metric definitions for device types.

## How to get to it

As the tenant owner, open Metrics under Configure → Telemetry at `/configure/telemetry/metrics/`.

## Driving it

The heading is Metrics. The table columns are Device type, Key, and Unit. The add form is `#add-metric` and posts to `create_metric`. Fields are `select[name=device_type]`, `input[name=key]`, and `input[name=unit]`. The empty state heading is No metrics.

Do not submit `#add-metric`. Do not copy keys into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

A 403 `canopy/closed.html` means Canopy is not reachable for this viewer. Record that as blocked. `/observe/telemetry/grafana/` redirects to this page. It is not a separate sidebar surface.
