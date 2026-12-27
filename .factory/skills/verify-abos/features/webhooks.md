# Webhooks

## Sub-features

The webhook source form.

## How to get to it

As the tenant owner, open Webhooks under Configure → Conduits at `/configure/conduits/webhooks/`.

## Driving it

The heading is Webhooks. The form posts to `create_webhook`. Fields are `select[name=device_id]` and `input[name=source_key]`. The submit button is Add webhook source.

Do not submit the form. Do not type a source key. Do not copy device identifiers into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

A 403 `canopy/closed.html` means Canopy is not reachable for this viewer. Record that as blocked. The legacy webhooks path redirects here.
