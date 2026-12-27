# Thresholds

## Sub-features

The threshold list.

## How to get to it

As the tenant owner, open Thresholds under Health & Events at `/health/thresholds/`.

## Driving it

`apps/canopy/views.py::home` with panel `thresholds` renders `canopy/home.html`. The heading is Thresholds. The table columns are Twin, Metric, Lower, and Upper. The add form is `#set-threshold` and posts to `set_threshold`. The empty state heading is No thresholds.

Do not submit `#set-threshold`. Do not type in `input[name=metric_key]`, `input[name=lower]`, or `input[name=upper]`. Do not copy twin labels into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

A 403 `canopy/closed.html` means Canopy is not reachable for this viewer. Record that as blocked. The legacy `/observe/health/thresholds/` path redirects here.
