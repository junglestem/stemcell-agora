# Notification routing

## Sub-features

Bindings from a threshold to a target.

## How to get to it

As the tenant owner, open Routing under Health & Events → Notifications at `/health/notifications/routing/`.

## Driving it

The heading is Notification routing. `section.stat-table` has a Routes `h2`. The bind form is `#route-threshold` and posts to `route_threshold`. Fields are `select[name=threshold_id]` and `select[name=target_id]`. The empty state heading is No routes.

Do not submit `#route-threshold`. Do not copy twin labels or target addresses into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

A 403 `canopy/closed.html` means Canopy is not reachable for this viewer. Record that as blocked. The legacy routing path redirects here.
