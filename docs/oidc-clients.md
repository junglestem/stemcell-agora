# OIDC issuer and its clients

Agora is the OIDC issuer and the **sole credential authority** for its own stack (`apps.oidc`, over `django-oauth-toolkit` 3.4.2). One Agora, one set of client apps. **Apps present their own login screens** and validate what the user typed against Agora through a **back-channel call** to the token endpoint (the OAuth password grant, for registered `login` clients only); users are never sent to Agora's screen (owner ruling, Dec 9, 2026, issue #34). Agora's own `/login/` is for logging into Agora itself. The contract an app is built against is [consumer-contract.md](consumer-contract.md) section 3. The issuer is this deployment's own FQDN under `.jstem.io`, set by `AGORA_ISSUER`, never hardcoded.

## Endpoints (all at the root, so `iss` is the bare origin)

| Path | |
| --- | --- |
| `/.well-known/openid-configuration`, `/.well-known/jwks.json` | discovery and the signing keys (RS256, `kid`) |
| `/token/` | **the password grant for `login` clients: the app's back-channel credential check** (below); client credentials for sync clients; and, for the superseded redirect flow, code exchange and refresh (rotating, reuse detected: a replayed refresh token revokes the family) |
| `/userinfo/`, `/revoke_token/` | the identity of the user whose credentials were just validated (`sub`, `email`, `name`, `grants`, `tier`, `rights`); the app revokes the token once it has read it |
| `/authorize/` | the superseded redirect flow: authorization code with **PKCE S256 only**; supports `prompt=login`, `prompt=none` and `max_age`. Still mounted for `web` clients; no app signs a user in through it |
| `/backchannel/password-reset/request/`, `…/validate/`, `…/complete/` | **forgot password for an app's own login screen** (issue #40): a registered `login` client's server issues, checks and completes a reset; generic answers, code by email through the outbox. Contract: [consumer-contract.md](consumer-contract.md) section 9 |
| `/sync/v1/reference/units` | read-only units, containers and quantity patterns for a sync client with `sync:read`. See [units.md](units.md). |

Deliberately **not** mounted: DOT's own management UI (a second identity write path), the device flow, introspection and RP-initiated logout (nothing in K1 uses them). Every RFC 9700 hardening gate in DOT is on, including hashed token storage at rest, **except the password-grant gate**, which is off by the owner's ruling (RFC 9700 §2.4 says the password grant must not be used). The exception is narrow: DOT lets only a client **registered** with that grant use it, and only `login` clients are (below); `oauth2_provider.W002` and DOT's per-request log line about it are silenced for that reason and nothing else is.

Discovery advertises exactly what is supported (RS256 only, response type `code`, PKCE `S256`, the claims below), so a relying party that trusts it cannot be led to an algorithm or flow Agora does not run.

Tokens: ID token and access token live `OIDC_TOKEN_SECONDS` (default 300); a refresh token lives `OIDC_REFRESH_SECONDS` (default a day). The claims are in [schema/claims-v1.md](schema/claims-v1.md). Access tokens are opaque; a relying party reads claims from the ID token or `/userinfo`.

A deactivated user is refused at the back-channel check and at refresh, and has every token and authorization grant revoked in the same transaction as the deactivation. `auth_time` is DOT's `last_login` for the user, so across several devices it reflects the latest sign-in, not the session's; do not use it as a per-session proof beyond what `prompt=login` already guarantees (the sign-in just happened).

## Declaring clients

Moab's and Canopy's declarations (a login client and a web client each) are ready to copy from [`deploy/oidc-clients.example.toml`](../deploy/oidc-clients.example.toml): replace `<stack>`; an unreplaced placeholder is refused. What those clients may rely on is pinned in [consumer-contract.md](consumer-contract.md).

The retired `moab-sync` and `canopy-sync` entries are skipped if they still appear in the deployed file. A stack's clients are declared in a TOML file, `OIDC_CLIENTS_FILE`, applied by `manage.py sync_oidc_clients` on every deploy. The file holds **no secret**.

```toml
[[clients]]
id = "moab-login"                # lower-case letters, digits, "-"
name = "Moab login screen"
kind = "login"                   # the app's own login screen: its server validates typed credentials back-channel (password grant)
audience = "moab"                # the audience Agora checks the user is in the reach of (the tier and rights it reports are this audience's projection); no redirect_uris, openid/profile/email only

[[clients]]
id = "moab"
name = "Moab"
kind = "web"                     # the superseded redirect flow: authorization code + PKCE (still registered; no app signs in through it)
audience = "moab"                # a catalog module with audience = true; the token carries only this module's roles
redirect_uris = ["https://moab.acme.jstem.io/oidc/callback/"]      # a plain origin and path (no placeholders); https only outside DEBUG; exact match

[[clients]]
id = "example-reference"
name = "Units reference reader"
kind = "sync"                    # a machine client: client credentials, for reference data
audience = "moab"
scopes = ["sync:read"]   # default for sync
```


A `login` client takes no `redirect_uris`; its grant (`password`) is fixed by its kind, as a `web` client's is the code flow and a `sync` client's is client credentials, so each kind can use only its own grant. A `web` or `login` client's scopes are within `openid profile email` (default all three); a `sync` client's limited to `sync:read`. A bad declaration fails the whole apply, naming the client; nothing is half-applied.

## Secrets

- A new client's secret is **generated once and printed once** by `sync_oidc_clients`, to be placed in the vault, **or** supplied up front through `OIDC_CLIENT_SECRET_<ID>` (the id upper-cased, `-` becomes `_`, for example `OIDC_CLIENT_SECRET_EXAMPLE_REFERENCE`).
- Re-running the sync never changes an existing secret. Rotation is explicit: `sync_oidc_clients --rotate <id>` (prints the new secret once) or the break-glass console ([breakglass.md](breakglass.md)). The old secret stops working at once; roll the new one into the client first if downtime matters.
- **Deploy hooks use `--vault-only`**: a new client without its `OIDC_CLIENT_SECRET_<ID>` is refused instead of generated, so a secret is never printed into a retained log. The Render pre-deploy command does this.
- Secrets are stored hashed in the database. They exist in plaintext only in the vault and in the client's own environment.

## Signing keys

- `OIDC_RSA_PRIVATE_KEY` (or `…_FILE`, a vault mount): a PEM. `manage.py generate_oidc_key` prints a new 3072-bit key to stdout and writes nothing. `manage.py check --deploy` refuses a deploy with no key or an invalid or weak one, and flags an inactive key that equals the active one.
- **Rotation** (a deploy procedure, not a UI): generate a new key; set the current key as `OIDC_RSA_PRIVATE_KEY_INACTIVE` and the new one as `OIDC_RSA_PRIVATE_KEY`; deploy. Both are published in the JWKS, so tokens signed by the old key still verify. After the longest token lifetime (`OIDC_TOKEN_SECONDS`, relying parties' JWKS refetch on an unknown `kid`) remove the inactive key and deploy again.
- Relying parties must refetch the JWKS on an unknown `kid` and keep a small clock leeway (S0 used 5 s; `jwcrypto`'s default 60 s is too generous for minutes-long tokens).

## The back-channel credential check

What an app's server sends and what it gets back is pinned in [consumer-contract.md](consumer-contract.md) section 3; what Agora does with it:

- `POST /token/` with `grant_type=password`, `username` (the email), `password`, `scope`, and the login client's credentials. Agora checks the pair with Django's `authenticate` through its one `EmailBackend` (PBKDF2 hashing, inactive users refused, an equalising dummy hash for unknown emails), the same path as its own login screen.
- A user is refused (`400 invalid_grant`, the same answer for every reason) when the password is wrong, the account is unknown or deactivated, the account is **throttled**, or the audience does **not reach** the user (`tier` empty: Canopy reaches the tenant owner and tenant administrator, Moab every tier with read access). A client that is not a `login` client is refused before any password is checked (so a web or sync client is no password oracle); an unknown client or wrong secret is `401 invalid_client`.
- **Throttling** is the project's existing login throttle (`apps/core/throttle.py`): 8 failures per account in 15 minutes by default (`AGORA_LOGIN_MAX_FAILURES`, `AGORA_LOGIN_WINDOW_SECONDS`), in its own scope (`backchannel`) so failures typed into an app's screen and into Agora's own screen do not lock each other out. It is per account only: the caller is the app's server, so one address stands for all of that app's users and counting it would lock them out together. Per-address throttling is the app's, on its own form.
- A success clears that account's failure count, and issues an access token (and a refresh token the app does not use) with `sub` resolvable at `/userinfo/`. DOT issues no ID token for this grant.

## The reset-coordination endpoints

Same client authentication as `/token/` (DOT's own check of the stored secret hash, HTTP basic or form post), and only a `login` client may call: a web client, a sync client, an unknown client or a wrong secret is `401 invalid_client`. The wire contract is [consumer-contract.md](consumer-contract.md) section 9; what Agora does:

- **Request** looks the account up by email, and only for an **active** account **in the client's audience reach** (the same entitlement as the credential check) creates a `ResetCode` and **commits one outbox row** carrying the code. The answer is `202 accepted` in every case, throttled or not. Nothing is sent from the request; the outbox's drain sends it.
- A code is eight characters from a 32-letter alphabet, kept only as an HMAC-SHA256 of (user, audience, code) under the secret key, single use, **30 minutes** (`AGORA_RESET_CODE_MINUTES`), bound to the audience of the client that asked, dead after **5 wrong guesses**, and voided by a newer code or by a completed reset. Wrong guesses also count against the account's throttle (`reset-code-guess`, per account only, the project's usual 8 in 15 minutes); requests count in `reset-code-request`. A blocked account gets the ordinary refusal even for the right code.
- **Complete** verifies, runs Django's password validators (a refusal does not spend the code), sets the password through `apps.accounts.services`, voids the account's other codes, and clears its failed-sign-in counts.

## Relying-party notes (for Moab and Canopy)

- One issuer URL: the public FQDN is what `iss` must equal, where the browser is sent, **and** where back-channel calls to `/token/`, `/userinfo/`, the JWKS go. A stack-internal address is not an option: the allowed hosts are the issuer's, so any other `Host` is refused with `400`.
- The relying party creates no users on first login: it identifies a `sub`, takes `tier` and `rights` from `/userinfo/` for the sign-in itself,. Authorization is `node_id in rights[verb]`.

## Bringing Moab and Canopy up on a stack (owner steps)

These need the Render workspace and the vault, so they are the owner's, not a script's. They follow the first deployment (issue #7) and use only what [deploy.md](deploy.md) already sets up.

1. **Declaration file.** Copy [`deploy/oidc-clients.example.toml`](../deploy/oidc-clients.example.toml), replace `<stack>`, and add it to `agora-web` as a Render secret file. Set `OIDC_CLIENTS_FILE` to its path (Render mounts secret files under `/etc/secrets/`). Not ready for Moab yet (it is paused)? Delete the `moab-login` and `moab` blocks from your copy and add them back at the Moab cutover; nothing else changes.
2. **Secrets.** The pre-deploy hook runs `sync_oidc_clients --vault-only`, which refuses a new client whose secret is not supplied. Generate one per declared client (`python -c "import secrets; print(secrets.token_urlsafe(48))"`), vault each, and set them on `agora-web`: `OIDC_CLIENT_SECRET_CANOPY_LOGIN`, `OIDC_CLIENT_SECRET_CANOPY` (and `OIDC_CLIENT_SECRET_MOAB_LOGIN`, `OIDC_CLIENT_SECRET_MOAB`). The same value goes into the matching app's own environment: the login client's secret for the app server's back-channel sign-in check (the web client's secret is for the superseded redirect flow and is not needed by an app that has dropped it).
3. **Deploy**, then check the result from the Render shell: `manage.py shell -c "from apps.oidc import services; print([(c['client_id'], c['kind'], c['audience'], c['redirect_uris']) for c in services.list_clients()])"` lists the six clients (and the callbacks of the two `web` ones).
4. **Prove it** with a throwaway test user holding one role in the audience (created in the console), from anywhere that reaches the issuer:

   ```
   CONTRACT_LOGIN_SECRET=… CONTRACT_WEB_SECRET=… CONTRACT_SYNC_SECRET=… CONTRACT_USER_EMAIL=… CONTRACT_USER_PASSWORD=… \
     python tools/check_consumer_contract.py --base-url https://agora.<stack>.jstem.io --audience canopy \
       --redirect-uri https://canopy.<stack>.jstem.io/oidc/callback/
   ```

   All checks must pass; it writes nothing in Agora. Deactivate the test user afterwards.
5. A **client secret rotation** later is `sync_oidc_clients --rotate <id>` (or the break-glass console); roll the new value into the app first if downtime matters (section above).
