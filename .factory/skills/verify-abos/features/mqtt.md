# MQTT

## Sub-features

Broker files and the credential issue form.

## How to get to it

As the tenant owner, open MQTT under Configure → Conduits at `/configure/conduits/mqtt/`.

## Driving it

The heading is MQTT. Broker configuration shows `pre#mqtt-passwd` and `pre#mqtt-acl`. The issue form posts to `issue_credential` and has `select[name=device_id]` and a button labeled Issue credential. A just-issued value is `code#issued-secret`.

Do not submit the form. Do not copy the passwd block, the acl block, or `#issued-secret`. Do not screenshot those nodes.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure) to the heading and the Issue credential button only.

## Gotchas

A 403 `canopy/closed.html` means Canopy is not reachable for this viewer. Record that as blocked. Issuing a credential shows a secret once and does not store it. This pass does not issue one.
