# Twins

## Sub-features

The twin registry list.

## How to get to it

As the tenant owner, open Twins under Monitor & Manage → Endpoint events at `/monitor/telemetry/twins/`. The group is linked when `apps/canopy/services.py::reachable` is true.

## Driving it

`apps/canopy/registry.py::browse` renders `canopy/registry_list.html`. The heading is Manage Twins. Search is `input#registry-search`. The Add control is `details.list-create > summary.list-add`. Do not open Add, do not type in the search, and do not change the rows-per-page select. Those actions are GETs, and Add leads to a create form.

Do not open a row. Detail and edit routes belong to this surface and write when submitted. Do not copy row text into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

A viewer who cannot reach Canopy gets `canopy/closed.html` at 403. That is a blocked drive, not a missing map. Tags is not this registry. Tags is a [placeholder](placeholders.md).
