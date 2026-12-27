# Notification targets

## Sub-features

Addresses an alert can be sent to.

## How to get to it

As the tenant owner, open Targets under Health & Events → Notifications at `/health/notifications/targets/`.

## Driving it

The heading is Notification targets. `section.stat-table` has a Targets `h2`. The add form is `#add-target` and posts to `create_notification_target`. Fields are `select[name=tenant_id]` and `input[name=address]`. The empty state heading is No targets yet.

Do not submit `#add-target`. Do not copy addresses into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare the empty state with E18 when it renders.

## Gotchas

A 403 `canopy/closed.html` means Canopy is not reachable for this viewer. Record that as blocked. The legacy targets path redirects here.
