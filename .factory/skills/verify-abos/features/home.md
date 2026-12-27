# Home

## Sub-features

The signed-in overview at `/`.

## How to get to it

As the tenant owner, open Home at `/`. Sign-in already lands here. Readiness is still Integration health, not this page.

## Driving it

A member who can open the deployment tenant gets `console/tenant_home.html`. The heading is `h1` with the text `Hi,` and the viewer's name. A signed-in member who cannot open the tenant gets `console/home.html` and the heading Agora. There is no form on either page.

Do not copy the greeting name into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure).

## Gotchas

`apps/console/views.py::home` chooses the template. Landing on `/` does not replace the Integration health readiness check in [Sign-in](sign-in.md).
