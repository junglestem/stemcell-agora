# Break-glass local access

The suite standard: Django local authentication stays enabled in every app, and exactly one break-glass account exists, provisioned from the command line, with a separate unadvertised sign-in path and a narrow scope. It is for the day the issuer's own configuration is broken and nobody can sign in through it. Everything it does is logged.

## What it is, and is not

- A row in `breakglass_breakglassaccount`, **not** a user: no tenant membership, no grants, no entry in the identity feed, and the app's `breakglass` module imports nothing of users, access, tenancy or locations (an import-linter contract).
- Its path is `BREAKGLASS_LOGIN_PATH` (default `local-access`, so `/local-access/login/`), configured, linked from nowhere, absent from every page and from robots. Set a different value per deployment; it is obscurity on top of, not instead of, the controls below.
- Scope: a **triage page** (is the signing key valid, are declared clients registered, is the database up, the feed head: counts and booleans, no identity data) and **repair of this app's own OIDC configuration**: rotate a client's secret and set a client's redirect URIs. It cannot read or change users, grants, tenants or locations.

## Provisioning and rotation (command line only)

```
manage.py provision_breakglass --generate        # prints the password once, for the vault
manage.py rotate_breakglass --generate
manage.py breakglass_status                      # exists? rotation required? last events
```

Without `--generate` the password comes from `BREAKGLASS_PASSWORD` or a prompt, never from an argument. It must be a generated secret of at least 20 characters. Unset the environment variable afterwards. Provisioning twice is refused.

## Controls

- **Single use.** A successful sign-in marks the account `rotation_required`; until `rotate_breakglass` runs, **even the correct password is refused** (and that attempt alerts too). Using it is an event that ends with a new vault entry.
- **Every outcome is recorded** in `breakglass_breakglassevent` (append-only: the database refuses update, delete and truncate): provision, rotate, sign-in success, failure, lock-out, refused-while-rotation-pending, each repair action (naming the client, never a secret) and sign-out, with time, address and user agent.
- **Alerts.** Each use, a lock-out and a refused correct password log at WARNING (`agora.breakglass`) and, when `BREAKGLASS_ALERT_TO` is set, are emailed through the outbox like all mail. Wire the log line to the deployment's alerting as well: email depends on the same stack.
- Throttled by account and address; one generic failure message for every refusal; equal work for an unknown username.
- The session lasts 30 minutes and cannot be extended.

## When to use it

1. `manage.py breakglass_status` and the deploy checks (`manage.py check --deploy`) first: most outages are a missing key or a bad declaration and need a deploy, not a login.
2. Sign in at the break-glass path, read the triage page.
3. Repair the OIDC configuration if that is the fault (a wrong redirect URI, a leaked or lost client secret).
4. Sign out. `rotate_breakglass --generate`, vault the new password, and record why it was used.

Recovering a lost in-app **owner** is separate, and there is no platform administrator to do it (the in-app platform layer was removed, stemcell-agora#21). The tenant owner is the top in-app authority, and the last owner cannot be removed or deactivated, so the way back in is a second owner added by the first. A locked-out owner uses the password-reset email. `manage.py bootstrap_tenant` runs once at deploy time, creating the instance's tenant and its first owner (an ordinary user holding an ordinary grant), and refuses once any tenant exists. Break-glass is not a way into identity: it repairs this app's OIDC configuration only (see above).
