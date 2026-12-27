# Devices

## Sub-features

The device list and the Device types tab on the same catalog.

## How to get to it

As the tenant owner, open Devices under Monitor & Manage → Endpoint events at `/monitor/telemetry/devices/`. Device types is not a sidebar leaf. It is the other tab, `/monitor/telemetry/device-types/`.

## Driving it

The heading is Manage Devices. `nav.list-tabs[aria-label="Device catalog"]` has Devices and Device types. Open the Device types tab with a GET and confirm the heading Manage Device types, then return to Devices.

Search is `input#registry-search`. The Add control is `details.list-create > summary.list-add`. Do not open Add, type in the search, or change the rows-per-page select. Do not open a row and do not submit a create, edit, or rebind form.

Do not copy identifiers into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

`apps/console/tests/test_console.py` asserts the sidebar has no Device types title. The tab is the shipped way to open that list. A 403 `canopy/closed.html` is a blocked drive.
