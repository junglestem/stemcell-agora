# Account and security

## Sub-features

Appearance on Account, and the change-password form on both Account and Security.

## How to get to it

Open the account menu `summary[aria-label="Account menu"]` and follow Account to `/settings/`. Security is `/settings/security/`. Do not screenshot the open menu. It shows the account email. Close it after the navigation, or open the paths directly.

## Driving it

Both pages use `accounts/settings.html`. The Account heading is Account. Appearance is `select#appearance` inside `#appearance-settings`. `apps/core/static/core/shell.js` saves that choice. Do not change it.

The Security heading is Security. Account also shows the password form. The form posts to `accounts:change_password` and the button is Change password. Fields are the current, new, and confirm passwords. Do not type in them and do not submit. A successful change signs out other sessions.

Read each heading. Do not copy the account email into evidence.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure) to `#appearance` and the Change password button. Do not submit either.

## Gotchas

Log out is [Sign-in](sign-in.md), not this page. `/account/profile` redirects to `/settings/`. `/account/password/` is the same change-password view and is not a sidebar link. Password reset is excluded in the [feature map](README.md) because it sends mail.
