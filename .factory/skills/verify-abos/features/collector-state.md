# Collector state

## Sub-features

The staged-snapshot totals for capture.

## How to get to it

As the tenant owner, open Collector state under Health & Events at `/health/collector-state/`. It sits beside Integration health. The view is `apps/console/views.py::collector_state`, and the same operator gate as Integration health applies: tenant owner or tenant admin.

## Driving it

The heading is Collector state. A Staged snapshot callout uses `CAPTURE_TOTALS_NOTE`. The coverage line is `p.capture-coverage`. Totals sit in `section.capture-card` under the heading All integrations. Figure values use `dd[id^=capture-total-]`. The wrapper `div[hx-get]` polls with `hx-trigger` set from the system beat.

Read the heading, the coverage line, and one figure id. Do not copy the beat or the figure values into evidence. This page has no mode or stewardship controls. Do not edit Integration health from here.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

The page is read-only (`@require_safe`). A poll replaces the totals. Re-read `p.capture-coverage` after a poll before comparing. A non-operator receives 404. That is a blocked drive.
