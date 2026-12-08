# OIDC issuer and its clients

Agora is the OIDC issuer for its own stack (`apps.oidc`, over `django-oauth-toolkit` 3.4.2). One Agora, one set of client apps. The issuer is this deployment's own FQDN under `.jstem.io`, set by `AGORA_ISSUER`, never hardcoded.

## Endpoints (all at the root, so `iss` is the bare origin)

| Path | |
| --- | --- |
| `/.well-known/openid-configuration`, `/.well-known/jwks.json` | discovery and the signing keys (RS256, `kid`) |
| `/authorize/` | authorization code with **PKCE S256 only**. Supports `prompt=login`, `prompt=none` and `max_age` (step-up). `prompt=none` answers `login_required` to an anonymous user and succeeds silently for a signed-in one. |
| `/token/` | code exchange, refresh (rotating, reuse detected: a replayed refresh token revokes the family), and client credentials for sync clients |
| `/userinfo/`, `/revoke_token/` | |
| `/sync/v1/feed` | the identity feed, see [sync-feed.md](sync-feed.md) |

Deliberately **not** mounted: DOT's own management UI (a second identity write path), the device flow, introspection and RP-initiated logout (nothing in K1 uses them; machine consumers use the feed). Every RFC 9700 hardening gate in DOT is on, including hashed token storage at rest.

Tokens: ID token and access token live `OIDC_TOKEN_SECONDS` (default 300); a refresh token lives `OIDC_REFRESH_SECONDS` (default a day). The claims are in [schema/claims-v1.md](schema/claims-v1.md). Access tokens are opaque; a relying party reads claims from the ID token or `/userinfo`.

A deactivated user is refused at refresh and has every token and authorization grant revoked in the same transaction as the deactivation. `auth_time` is DOT's `last_login` for the user, so across several devices it reflects the latest sign-in, not the session's; do not use it as a per-session proof beyond what `prompt=login` already guarantees (the sign-in just happened).

## Declaring clients

A stack's clients are a TOML file, `OIDC_CLIENTS_FILE`, applied by `manage.py sync_oidc_clients` on every deploy. The file holds **no secret**.

```toml
[[clients]]
id = "moab"                      # lower-case letters, digits, "-"
name = "Moab"
kind = "web"                     # a relying party: authorization code + PKCE
audience = "moab"                # a catalog module with audience = true; the token carries only this module's roles
redirect_uris = ["https://moab.acme.jstem.io/oidc/callback/"]      # https only outside DEBUG; exact match

[[clients]]
id = "moab-sync"
name = "Moab identity cache"
kind = "sync"                    # a machine client: client credentials, for the identity feed
audience = "moab"
scopes = ["sync:read", "sync:credentials"]   # default for sync; omit sync:credentials for a client with no cached login
```

A `web` client's scopes are within `openid profile email` (default all three); a `sync` client's within `sync:read sync:credentials`. A bad declaration fails the whole apply, naming the client; nothing is half-applied.

## Secrets

- A new client's secret is **generated once and printed once** by `sync_oidc_clients`, to be placed in the vault, **or** supplied up front through `OIDC_CLIENT_SECRET_<ID>` (the id upper-cased, `-` becomes `_`, for example `OIDC_CLIENT_SECRET_MOAB_SYNC`).
- Re-running the sync never changes an existing secret. Rotation is explicit: `sync_oidc_clients --rotate <id>` (prints the new secret once) or the break-glass console ([breakglass.md](breakglass.md)). The old secret stops working at once; roll the new one into the client first if downtime matters.
- **Deploy hooks use `--vault-only`**: a new client without its `OIDC_CLIENT_SECRET_<ID>` is refused instead of generated, so a secret is never printed into a retained log. The Render pre-deploy command does this.
- Secrets are stored hashed in the database. They exist in plaintext only in the vault and in the client's own environment.

## Signing keys

- `OIDC_RSA_PRIVATE_KEY` (or `…_FILE`, a vault mount): a PEM. `manage.py generate_oidc_key` prints a new 3072-bit key to stdout and writes nothing. `manage.py check --deploy` refuses a deploy with no key or an invalid or weak one, and flags an inactive key that equals the active one.
- **Rotation** (a deploy procedure, not a UI): generate a new key; set the current key as `OIDC_RSA_PRIVATE_KEY_INACTIVE` and the new one as `OIDC_RSA_PRIVATE_KEY`; deploy. Both are published in the JWKS, so tokens signed by the old key still verify. After the longest token lifetime (`OIDC_TOKEN_SECONDS`, relying parties' JWKS refetch on an unknown `kid`) remove the inactive key and deploy again.
- Relying parties must refetch the JWKS on an unknown `kid` and keep a small clock leeway (S0 used 5 s; `jwcrypto`'s default 60 s is too generous for minutes-long tokens).

## Relying-party notes (for Moab and Canopy)

- Two issuer URLs may be needed: the public FQDN (what `iss` must equal and where the browser is sent) and a stack-internal address for back-channel calls to `/token/`, `/userinfo/`, JWKS and the feed.
- The relying party keeps no local users and creates none on first login: it identifies a `sub`, takes `grants` from the ID token, and reads the rest from its feed cache ([sync-feed.md](sync-feed.md)). Authorization is `node_id in grants[role]`.
