# Sign-in

## Sub-features

Credential entry, authenticated landing, and sign-out.

## How to get to it

Open `ABOS_VERIFY_URL` in a fresh context. An unsigned request for a protected page redirects to `/login/`.

## Driving it

The form is `form.login`. Fill `input[name=email][type=email]` (accessible name Email) and `input[name=password][type=password]` (accessible name Password) from Launch. Activate `button[type=submit]` whose text is Sign in. Sign-in lands on `/`. Readiness is still Integration health: open `/health/integration-health/` and confirm the heading Integration health and `aside.shell-sidebar`.

Open `summary[aria-label="Account menu"]` and activate the Log out button inside `details.shell-account`. Do not screenshot the open menu. Revisit `/health/integration-health/` and confirm the path is `/login/` with a `next` query.

Screenshot `/login/` before typing. The fields must be empty in that image.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). On the 2026-12-27 proof pass at 1280×800 the empty form measured: email and password inputs 48px high and 8px radius; 11.25px between email and password and between password and the button; Sign in button 42.5px high and 12px radius. The input radius and the gaps match `.login` in `apps/core/static/core/base.css`. The button radius is the active `--primary-button-radius` on that render, not the stock signed-in 6px token. The full E1–E24 prose verdict stays blocked while `element-standards.md` is absent.

## Gotchas

Keep the account email, the password, and filled fields out of evidence. The login wallpaper is `agora-login-wallpaper-hallstatt.jpg`. A dark color scheme uses the same asset with a different card edge. Either render is the sign-in page.
