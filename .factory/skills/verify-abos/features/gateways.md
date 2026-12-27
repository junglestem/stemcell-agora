# Gateways

## Sub-features

The gateway registry list.

## How to get to it

As the tenant owner, open Gateways under Monitor & Manage → Endpoint events at `/monitor/telemetry/gateways/`.

## Driving it

The route is `admin_gateways_view`, which calls `apps/canopy/registry.py::browse` for the gateways section. The heading is Manage Gateways. Search is `input#registry-search`. The rows-per-page control is `select[name=per_page]`. The Add control is `details.list-create > summary.list-add`.

Do not open Add, type in the search, change rows per page, or follow a sort link. Do not open a row. Gateway edit and delete live on the legacy `/observe/registry/gateways/<pk>/` routes and are not this list.

Do not copy hostnames, zones, or site names into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

A 403 `canopy/closed.html` means Canopy is not reachable for this viewer. Record that as blocked.
