# Consumer contract v3: Moab and Canopy as clients of Agora

Status: **v3**, Agora side built and verified (issues #8 and #34). v1 (PR #18) was pull-only; the owner ruled on Dec 8, 2026 that the change path is **push-on-change** ([sync-push.md](sync-push.md)) and that pull is for initial sync and recovery only (v2). On **Dec 9, 2026** the owner **revised the login model**: each app presents **its own login screen** and validates what the user typed against Agora through a **back-channel call**; users are never redirected to Agora's screen. That supersedes the redirect-based sign-in of v1 and v2. What changed in v3 is sections 1, 2, 3, 6, 7, 8 and 10 (and the intro); sections 4 and 5 (claims, roles, the identity cache and its push) are as they were. Audience: the Canopy-side PR (a client seat, building now) and the Moab cutover (paused by the owner; its client is registered, nothing is built in stemcell-moab). This page is the one place a client PR is checked against. It summarizes and pins; the normative details live in the pages it links, and the tests named at the end execute it.

Roles in the design (ruling 5, Dec 7, 2026; login model Dec 9, 2026): **Agora is the master and the only writer** of users, roles, grants and passwords, and **the sole credential authority**. An app shows its **own** login screen, with its own branding, built on Django's built-in auth machinery. On submit it **validates the credentials against Agora back-channel** (server to server) and, on success, starts its **own local session**. The app holds a **read-only cache** of identity that Agora **pushes** changes into (and that it first fills, and reconciles, by pulling a feed), and when Agora is unreachable it **authenticates silently against that cache**: the user sees the same form and no error. The cache is the backup desk: it keeps logins working through an outage. A client never creates a user, edits a grant or changes a password.

On **Dec 9, 2026** the owner also ruled that **forgot password works in place on every login screen**, coordinated through Agora (issue #40): section 9 is the contract for it. Agora's **own** login screen (`/login/`) stays, for logging into Agora itself (the console and the account pages). It is not part of any app's sign-in.

## 1. Endpoints

`{issuer}` is the stack's own Agora origin, `https://agora.<stack>.jstem.io`, a bare origin and the OIDC `iss`. Everything is at the root.

| What | Where | Notes |
| --- | --- | --- |
| Discovery | `GET {issuer}/.well-known/openid-configuration` | `issuer` must equal the configured one. Advertises exactly: response type `code`, grant types (`authorization_code`, `refresh_token`, `client_credentials`, `password`), ID token alg `RS256`, PKCE `S256`, client auth `client_secret_post` and `client_secret_basic`, scopes, claims. |
| Signing keys | `GET {issuer}/.well-known/jwks.json` | RS256, `kid`. During a key rotation two keys are published. Refetch on an unknown `kid`. |
| Token | `POST {issuer}/token/` | **`password` (login clients only): the back-channel credential check of section 3, the sign-in path.** Also `client_credentials` (sync clients only: the feed token) and, for the superseded redirect flow, `authorization_code` and `refresh_token` (web clients only). |
| UserInfo | `GET {issuer}/userinfo/` with the user's access token | The identity the credentials belong to: `sub`, `email`, `name`, `grants`, `tier`, `rights` (section 4). |
| Revoke | `POST {issuer}/revoke_token/` | The login client revokes the token it was given once it has read the identity. |
| Authorize | `GET {issuer}/authorize/` | The superseded redirect flow (web clients; section 2). **Not the sign-in path**: an app never sends a user here. code + PKCE **S256 only**; `prompt=login`, `prompt=none`, `max_age`; success and error redirects carry `iss` (RFC 9207). |
| Identity feed | `GET {issuer}/sync/v1/feed?after=<cursor>&limit=<n>` with a sync client's token | [sync-feed.md](sync-feed.md). Initial sync and recovery. |
| Reference data: units, containers, patterns | `GET {issuer}/sync/v1/reference/units` with a sync client's token (`sync:read`) | [units.md](units.md). Whole document, `ETag`/`If-None-Match`, read-only; Agora authors, the consumer reads. |
| Identity push | `POST {push_url}` **on the consumer**, called by Agora | A signed feed page, [sync-push.md](sync-push.md). The consumer mounts the URL; Agora's declaration of the sync client names it (`push_url`). The change path. |

Not mounted, so do not build on them: introspection, device flow, RP-initiated logout, dynamic registration, DOT's management UI. Agora's own `/login/` is for Agora; an app does not post to it.

## 2. The registrations

Declared in the stack's clients file; the ready-to-copy declaration is [`deploy/oidc-clients.example.toml`](../deploy/oidc-clients.example.toml) (replace `<stack>`). Mechanics, secrets and rotation: [oidc-clients.md](oidc-clients.md).

| `client_id` | kind | audience (roles issued) | grant | scopes | redirect URI |
| --- | --- | --- | --- | --- | --- |
| `canopy-login` | login | `canopy` | `password` | `openid profile email` | none |
| `canopy-sync` | sync | `canopy` | `client_credentials` | `sync:read sync:credentials` | none (optional `push_url`, below) |
| `canopy` | web | `canopy` | `authorization_code` | `openid profile email` | `https://canopy.<stack>.jstem.io/oidc/callback/` (superseded, below) |
| `moab-login` | login | `moab` | `password` | `openid profile email` | none |
| `moab-sync` | sync | `moab` | `client_credentials` | `sync:read sync:credentials` | none (optional `push_url`, below) |
| `moab` | web | `moab` | `authorization_code` | `openid profile email` | `https://moab.<stack>.jstem.io/oidc/callback/` (superseded, below) |

- **The `login` client is the app's sign-in.** Its secret lives in the app's server environment and is used only by the app's server, in the back-channel call of section 3; it never reaches a browser. A login client takes no redirect URI and can ask only for `openid profile email`. **It is the only kind that may use the password grant**: Agora's token endpoint refuses that grant to a web client, a sync client and an unregistered client alike (section 8), so a registration, not a configuration flag, is the restriction. (RFC 9700 says the password grant must not be used; it is on here by the owner's ruling of Dec 9, 2026, and for registered login clients only.)
- All six are **confidential** clients: the secret goes in the app's own environment from the vault, `OIDC_CLIENT_SECRET_<ID>` on Agora's side (`OIDC_CLIENT_SECRET_CANOPY_LOGIN`, `…_CANOPY_SYNC`, `…_CANOPY`, `…_MOAB_LOGIN`, `…_MOAB_SYNC`, `…_MOAB`), the same value in the app (the app's own variable names are its choice). Agora stores only a hash.
- A login or web client can never ask for the feed scopes, and a sync client can never obtain a user token. The audience is fixed by the registration: a login client for `canopy` is told only what Canopy may see (its `tier` and `rights`, and its own stored `canopy.*` roles in the legacy `grants`), whatever the user holds elsewhere, and Agora refuses a user the audience does not reach (`tier` empty, section 4; section 3).
- **The redirect flow is superseded, not yet removed.** The `web` clients and `/authorize/` are still registered and mounted so nothing breaks, but no app signs a user in through them and a conformant app does not. Retiring them is a follow-up for the owner (issue #34). If an app still mounts `/oidc/callback/`, that path remains the registered one (redirect URIs are exact; a mismatch is an error page, never a redirect).
- Every client is first party: no consent screen.
- **The push URL is a contract too.** A sync client subscribes by `push_url = "https://<app>.<stack>.jstem.io/sync/push/"` in the declaration (https, a DNS name under `.jstem.io`; [sync-push.md](sync-push.md) section 1). The example file has it commented out for both apps; the app's PR names the path it mounts, and the line is enabled when the receiver is deployed.

## 3. Sign-in: the app's own screen, validated back-channel

**The app presents its own login screen** (its own branding, its own URL, Django's built-in auth machinery: a login view and form, an authentication backend, `login()` and sessions). The user is never sent to Agora and never sees an Agora page. **Agora does not render anything for an app's sign-in; it only answers the credential check.** A shared session across the tenant's app subdomains may pass an already-authenticated user through silently, so the form appears only when there is no session to honor; that is the owner's ruling and **its mechanism is not specified here** (open question on issue #34; nothing below depends on it).

On submit, the app's **server** does the following. The browser never talks to Agora.

1. **Validate the credentials back-channel.** `POST {issuer}/token/`, form-encoded, over TLS, to the public issuer URL (section 7), with the login client's credentials (HTTP basic or form post):

   ```
   grant_type=password
   username=<the email as typed>        # the OAuth parameter is named `username`; Agora's account key is the email (case and surrounding spaces ignored)
   password=<the password as typed>
   scope=openid profile email
   client_id=<app>-login   client_secret=<from the vault>
   ```

   This is django-oauth-toolkit's standard password grant and nothing else: no bespoke protocol. Agora checks the pair with Django's `authenticate` (the same backend, hasher and active-user rule as its own login) and answers:

   | Answer | Meaning | The app |
   | --- | --- | --- |
   | `200` with `access_token` | The credentials are right, the user is active, and holds at least one role in this client's audience. | Continue at step 2. |
   | `400 invalid_grant` | Refused. **One answer for every reason**: wrong password, unknown email, deactivated user, not in this app's reach, too many recent failures (below). Agora never says which. | Show the form again with **one generic message** (do not say which part was wrong or that the account is locked). Do **not** fall back to the cache: Agora answered. |
   | `401 invalid_client` | The app's own configuration: unknown client id or wrong or rotated secret. Not the user's fault, and Agora answered (not an outage). | Fail the sign-in with a generic "sign-in is unavailable" and alert the operators. Do **not** fall back to the cache (that would hide a broken deployment). |
   | `400 unauthorized_client`, `invalid_scope`, `invalid_request` | A bug in the app's call (wrong client kind, scope outside `openid profile email`, empty field). | As `invalid_client`. |
   | connection refused, timeout, DNS failure, `5xx` | Agora is unreachable. | **The outage path of section 6** (silent cache authentication). |

2. **Read the identity.** `GET {issuer}/userinfo/` with `Authorization: Bearer <access_token>` returns `sub`, `email`, `name`, `grants`, `tier` and `rights` (section 4). DOT issues **no ID token** for this grant, so there is no ID token to verify: the identity comes from Agora's own response to your own authenticated call over TLS. Then `POST {issuer}/revoke_token/` for the token (the app has no further use for it; the session is the app's own, step 4). A failure to revoke is harmless (the token lives `OIDC_TOKEN_SECONDS`, 300 by default) and is not a sign-in failure. The refresh token that comes with it is **not used**: do not store it.
3. **Resolve the identity by `sub`.** The app's session identifies a **`sub`** and nothing else. Do not create a user on first login and never store the password. Take `tier` and `rights` from `/userinfo/` for the sign-in itself; once the cache holds the user, every later request reads them from the cache, which the push keeps current. If the cache already says the user is inactive or outside this app's reach (`tier` empty), the push is ahead of the response: refuse the sign-in. Everything else (names of nodes, other users) comes from the cache.
4. **Start the app's own local session** with Django's `login()` (the session key is cycled). It is a session of `{sub, mode: "agora"}`. From here the session is the app's: its lifetime, its idle rules and its logout are the app's own, signing out of one app signs out of that app only, and Agora holds no session for it. (Django's `login()` fires `user_logged_in`, whose default receiver updates `last_login` on the user row; for a cache-backed user the cache is read-only by design, so disconnect that receiver or give the user object a no-op `save`.)

**Throttling.** Agora counts failed validations **per account** (default 8 failures in 15 minutes, `AGORA_LOGIN_MAX_FAILURES` and `AGORA_LOGIN_WINDOW_SECONDS`, the same limits as its own login) and then refuses that account at the back-channel with the ordinary `invalid_grant` **even for the right password**, until the window passes; a success clears the account's count. It cannot count per client address, because every call comes from the app's server: so **the app must throttle by the real client address (and by account) on its own form**, in front of the call, and must not forward a user's attempts faster than that. Back-channel failures and Agora's own login failures are counted separately and do not lock each other out. Rate limiting by address is the app's; locking an account is Agora's.

**What the app must not do:** put the login client's secret anywhere a browser can read it; call the token endpoint from the browser; log the password, the secret or the access token; treat any 4xx as an outage; follow redirects on the token endpoint.

**Revocation after sign-in** is the push, as before: a pushed row for the user (inactive, or `tier` empty for this app) ends every session of that `sub` at once, and an established session is authorized from the cache's `rights`, not from the claims read at sign-in ([sync-push.md](sync-push.md) section 7). Because the app no longer holds a refresh token, **the backstop when the push path is down is the reconcile pull** (silence detection of three heartbeats, then a pull that applies the deactivation; every 15 minutes at worst) and the app's own session lifetime; a refresh answering `invalid_grant` is no longer part of the model. Keep app sessions no longer than Agora's own (12 hours by default).

## 4. Claims and roles

The ID token and `/userinfo` carry (full rules: [schema/claims-v1.md](schema/claims-v1.md)):

```json
{
  "sub": "0c5e5d3a-0b1d-4a52-9d6a-4f3c2b1a0e9d",
  "email": "olive@acme.example",
  "name": "Olive Owner",
  "grants": {},
  "tier": "tenant_owner",
  "rights": {"view": ["9b21…", "c47e…", "d83a…"]}
}
```

**Option A (owner ruling, Dec 9, 2026): a client app authorizes from `tier` and `rights`, not from a role it was granted.**

- `tier` is the highest tier the user holds, or `""` (empty string) when this audience does not reach them (never `null`: a JWT library rejects a null claim value, and every carrier says the same thing). Tenant side, highest first: `tenant_owner`, `tenant_admin`, `site_manager`, `site_user`; client side: `client_manager`, `client_site_user`.
- `rights` is `{verb: [node ids]}` for `view`, `update`, `create`, `delete`: the nodes where the user may do that, **already expanded** (a right held at the corporate node is listed at every active site below it, with the tenant-wide read and the client read-only cut-down applied; a per-user `right_*` override is visible here). Authorization is a string match: **`node_id in rights[verb]`**. A client never walks the tree or expands inheritance. `sub` is permanent; email can change.
- **What each audience is shown.** **Canopy:** the tenant owner and the tenant administrator, **view only** (the nodes they can read). Site managers, site users and client users are absent (`tier` empty). **Moab:** every tier with at least read access, client manager and client site user included, restricted to the nodes they can read, **view only**: neither audience is ever sent a write verb. The tenant owner is in both audiences. A stored `moab.*` row adds no node.
- **Entitlement is reach.** A user is entitled to an app (back-channel password check, password reset, `password_hash` in the feed) exactly when `tier` is not empty for it. An empty `grants` does not withhold it.
- `grants` (`{role key: [node ids]}`, expanded, the audience's own roles only) is **legacy**: the `canopy.*` / `moab.*` rows stored before Option A. Nothing can grant them now and they confer nothing; do not authorize from them.

The legacy role keys, fixed by the central catalog (`apps/access/catalog.toml`, a repo file changed by pull request), that can still appear in `grants`:

| Audience | Role keys | Basis |
| --- | --- | --- |
| `canopy` | `canopy.admin`, `canopy.manager`, `canopy.viewer` | Stored rows only (superseded by `tier` and `rights`; nothing grants them). Canopy's *corporate* flag was never a role: it is the node a grant sits on. |
| `moab` | `moab.operator`, `moab.viewer` | Stored rows only (superseded by `tier` and `rights`; nothing grants them). Moab has no anonymous key; the public kiosk view is gone. |

`moab.owner` was removed (stemcell-agora#145). It is not in the catalog, nothing grants it, and migration `access.0005` deletes grants of it. It does not appear in `grants`.

A change to a role key is a change to the catalog first. Tenant-administration and locations roles (`agora.*`) never appear in any token or feed; their effect arrives as `tier` and `rights`.

## 5. The identity cache: push for change, pull for initial sync and recovery

One-directional, ordered, replay-safe. [sync-push.md](sync-push.md) is normative for the push and the gap rules; [sync-feed.md](sync-feed.md) for the page shape, the apply rule and the pull. In short:

- **Changes are pushed.** Agora POSTs a signed feed page to the consumer's `push_url` as each change commits, and a heartbeat (an empty page) every 60 s when idle. The body is a JWS (RS256, the issuer's key); the consumer verifies it (including `exp`: some libraries skip it unless it is listed), applies the page, and replies `200 {"cursor": <its cursor>}`. Agora's next push starts at that cursor.
- **One apply rule** for pushed and pulled pages, in one transaction with the cursor row locked: apply only when `page.after == cursor`; `after` below the cursor is STALE (ignore), above is a GAP (apply nothing, reconcile); a changed `epoch`, or a page that follows the cursor yet has `head` below it, is a RESET (delete the cache, start from 0). Refuse a `version` you do not know; check `issuer` and `audience`.
- **A gap is detectable and recoverable.** Every page names the position it follows (`after`) and Agora's `head`; the consumer sees a gap from `after` beyond its cursor, a `head` it stays behind, or **three heartbeat intervals of silence**. Recovery is a pull from the cursor (and the reply cursor alone also makes Agora send the missing range again).
- **Pull is initial sync and recovery**, not the change path: at startup, after a RESET or GAP or silence, and as a safety reconcile every 15 minutes. Get a token with `grant_type=client_credentials`, `scope="sync:read sync:credentials"` as the sync client (`canopy-sync` / `moab-sync`); fetch a fresh one on a 401. Pull `after=<cursor>` until `has_more` is false.
- No tombstones: users, tenants and nodes are deactivated (`is_active: false`), never deleted. A user row's absence means "unchanged".
- **Revocation** is the push: a user row that is inactive, or whose `tier` is empty for the app, ends every session of that `sub` at once; changed `rights` apply to the next request ([sync-push.md](sync-push.md) section 7). The backstop when the push path is down is the reconcile pull and the app's session lifetime (section 3); there is no refresh token.
- The cache is read-only **in the database**: the web process connects with a `SELECT`-only role on the cache tables, and a separate sync process is the only writer (the push receiver writes through it, never through the web role). The app's Django auth machinery (login view, backend, `login()`, sessions) runs over this cache: the user object it hands to Django is keyed by `sub` and backed by the cache, **no identity row is ever created or edited by a sign-in**, there is no local password store and no local grant editor.
- Locations are not in the feed (a later tier).

## 6. Outage: silent cache authentication

The user's experience in an outage is **no experience at all**: the same login screen, the same form, no error, no "offline mode" banner, no redirect. The app does the difference behind the form.

**Trigger.** Only when the back-channel call of section 3 finds Agora **unreachable** (connection refused, timeout, DNS failure, HTTP 5xx from the issuer) does the app authenticate against its identity cache instead, and only with `sync:credentials`. Any 4xx from Agora is Agora answering, not an outage (`invalid_grant` is a refusal; `invalid_client` is a broken deployment): neither falls back. A failed back-channel call is also an outage observation for the freshness clock, exactly as a failed reconciliation pull is ([sync-push.md](sync-push.md) section 8): it sets `outage_since` if that is not already set. A back-channel 2xx or 4xx ends the outage observation, including when sync is still failing.

**Procedure.** Exactly "Cached login" in [sync-feed.md](sync-feed.md): refuse when the cache is staler than the owner's limit (**8 hours of reachable-but-unsynced time by default, provisioned on Agora and carried in every page as `policy.cached_login_max_age_seconds`**), throttle, constant-time PBKDF2-SHA256 check against `password_hash` (a dummy hash for an unknown email), require `is_active` and a non-empty `tier` for this app, then a session of `{sub, mode: "cache"}` whose claims are re-read from the cache on every request. `password_hash` is `null` for anyone not entitled to the app, who therefore cannot cache-login. A failure here shows the same one generic message as an `invalid_grant`.

**The owner's outage rules (Dec 9, 2026):**

- **Silent.** The user never learns the outage happened (no error, no bounce to anywhere). Operators see it: the app exposes `age`, `outage_since` and the mode of each session in its own logs.
- **MFA is off in outage mode.** A cache-mode sign-in has no second-factor step, and **cached passwords rule**: the password hash last synced is the only check, so a password changed at Agora during the outage is not yet known (the old one works and the new one does not, until the cache catches up); the owner accepts this. Agora has no second factor today (TOTP is deferred, [rbac.md](rbac.md)); if one is added, it is a separate decision, and the outage rule stands: cache-mode sign-in carries none.
- **The freshness clock runs only while Agora is reachable, so the cache never expires during an outage.** When reachability is confirmed, the clock resumes at its pre-outage age. Only successful catch-up or a verified push confirming the cache is at the feed head resets the age to zero. If login works while sync fails, reachable time continues to accumulate until cached authentication is refused. See [sync-push.md](sync-push.md) section 8 for the formula and how it applies to cache-mode sessions.
- **After the outage**, the next sign-in is validated by Agora again (section 3). A cache-mode session already established stays valid and is revoked by the push like any other, once Agora can say so.

Local auth in the client that remains beyond this is the **break-glass** path of the suite standard (local per app, never synced, unchanged), not a normal sign-in path.

## 7. Back-channel calls and hosts

Call `/token/` (the login check included), `/userinfo/`, `/revoke_token/`, the JWKS and the feed at the **public issuer URL** (`https://agora.<stack>.jstem.io`). Do not use a stack-internal address: Agora's `ALLOWED_HOSTS` holds the issuer host only (plus Render's own), so a request arriving with any other `Host` is refused with `400` (verified against a production-posture run). The `iss` claim and every endpoint in discovery are the public ones whichever address was used. Verify TLS. Do not follow redirects on the token endpoint.

## 8. What the client will see

| Where | Response | Meaning |
| --- | --- | --- |
| `/token/` (password) | `200` + `access_token` | Credentials valid for a user holding a role in this client's audience. Read `/userinfo/`. |
| `/token/` (password) | `400 invalid_grant` | Credentials refused: wrong, unknown, deactivated, not in this audience's reach, throttled, or a client that is not a login client. Agora answered; **not** an outage, no cache fallback. |
| `/token/` (password) | `401 invalid_client` | Unknown client id, or wrong or rotated secret. A deployment bug, not the user's. |
| `/token/` (password) | `400 invalid_scope` | A scope outside `openid profile email` (a login client can never ask for the feed scopes). |
| `/token/` (other grants) | `400 invalid_grant` / `unauthorized_client` | A login client used another grant, or another kind used the password grant. A bug in the call. |
| `/userinfo/`, feed | `401` | expired or revoked token: for the feed get a new one; for `/userinfo/` repeat the sign-in. |
| feed | `403 insufficient_scope` | the token's client is not a sync client. |
| feed | `400 invalid_request` | malformed `after` or `limit`. |
| anything | connection error, timeout, `5xx` | Agora is down: the outage path (section 6). |
| `/authorize/`, `/token/` (code, refresh) | as in v2 | The superseded redirect flow; see section 2. |

## 9. Forgot password: reset coordination (issue #40)

The owner ruled on Dec 9, 2026 that **forgot password works in place on every suite login screen**, coordinated through Agora, which owns the password lifecycle. The app's screen collects the email and the new password **itself**; the app's **server** calls three endpoints on Agora. Agora renders nothing, the user is never sent to an Agora page, and a client never changes a password (it asks Agora to).

**The person's path.** On the app's login screen: "Forgot password?" swaps in an email field (in place, no navigation) → the app calls *request* → the person receives an email from Agora with an **8-character code** (`ABCD-EFGH`; letters and digits without `0 O 1 I`) → the app's screen shows a code field and two new-password fields → the app calls *validate* when the code is entered (optional, to move to the next step) and *complete* on submit → "Your password has been changed. Sign in." The next sign-in is the ordinary back-channel check of section 3 with the new password.

**Who may call.** Only a registered **`login`** client (`canopy-login`, `moab-login`), authenticated exactly as at `/token/`: HTTP Basic or `client_id` + `client_secret` form fields, TLS, the public issuer URL (section 7). A web client, a sync client, an unknown client, a wrong secret or no credentials is `401 invalid_client` (with a `WWW-Authenticate: Basic` header), the same answer as `/token/`. No cookies, no CSRF token, no browser: this is server to server, and the secret never reaches a browser. The code is bound to the audience of the client that asked for it: a code issued to `canopy-login` is useless to `moab-login`.

All three are `POST`, form-encoded, at the root, and every response is JSON with `Cache-Control: no-store`. Any other method is `405 {"error": "method_not_allowed"}` with `Allow: POST` and that same cache header.

| Step | Request | Answers |
| --- | --- | --- |
| **Request** `POST {issuer}/backchannel/password-reset/request/` | `email=<as typed>` (case and surrounding spaces ignored) + client credentials | `202 {"status": "accepted"}`. **Always**: for an unknown email, a deactivated account, an account this client's audience does not reach, and a throttled caller alike. If (and only if) the account is active and in the audience's reach (`tier` not empty, section 4), Agora queues the code email. `400 {"error": "invalid_request"}` only for a missing or empty field. |
| **Validate** `POST {issuer}/backchannel/password-reset/validate/` | `email`, `code` (as typed: case, spaces and the hyphen are ignored) + client credentials | `200 {"valid": true}`, or `400 {"error": "invalid_code"}`. Does **not** spend the code. |
| **Complete** `POST {issuer}/backchannel/password-reset/complete/` | `email`, `code`, `new_password` (as typed, never trimmed) + client credentials | `200 {"status": "ok"}`: the password is changed and the code is spent. `400 {"error": "invalid_code"}`: any problem with the code. `400 {"error": "invalid_password", "messages": ["…"]}`: the password fails Agora's validators (Django's, the same as the browser flow); **the code is still live**, show the messages and let the person try again. |

Any `4xx` other than the `401` above is Agora answering, never an outage. If Agora is **unreachable**, the app shows its one generic "could not complete that right now, try again later" message: there is **no cache fallback for a reset**, because a reset is Agora's alone (section 6's cache is for sign-in only).

**What the app shows.** After *request*, always the same sentence whatever happened: "If that address belongs to an account that can use <App>, a code is on its way." Never say whether the account exists. For `invalid_code`, one sentence ("That code did not work. Check it, or ask for a new one."): expired, spent, wrong, someone else's and too-many-tries are one answer by design.

**The code and its limits** (so a screen's copy can be honest): it lives **30 minutes** (`AGORA_RESET_CODE_MINUTES`), works **once**, and **dies after 5 wrong guesses**; a new *request* voids the earlier code for that app, and two requests that overlap still leave only the newer code usable. Agora also throttles per account (the same 8-in-15-minutes limits as sign-in, separate counters for requests and for guesses) and, as at sign-in, **cannot throttle by client address** because every call comes from the app's server: **the app must throttle by the real client address (and by account) on its own form** before it calls Agora, and must not forward a person's attempts faster than that. A blocked account gets the ordinary answers (`202` for *request*, `invalid_code` for the others, even for a right code), never a distinct "locked" one.

**What completing does.** Agora sets the password (a new hash, `password_hash` in the feed changes with it and reaches the apps' caches by push as for any change), ends every Agora browser session of that account, voids every other live code, and clears that account's failed-sign-in counts so a person is not locked out by their own earlier typos. It does not sign anyone in: the app sends the person to its own sign-in. An established session in an app is the app's own and ends by its own rules (section 3).

**Mail.** The code reaches the person **only** through Agora's transactional outbox: *request* commits one outbox row and returns; nothing is sent from the web request, and no SMTP credential exists on the web service. The outbox is drained by the worker (the owner's ruling on PR #36: mail is Huey's in every deployment; until the Huey worker lands in this repo the drain is the existing `send_outbox` command, which this feature neither adds to nor bypasses). Delivery is therefore asynchronous: the app's screen must not promise a delivery time. The code is stored only as a keyed hash and the mail body is scrubbed after it is sent.

**What the app must not do:** call these from a browser; log the code, the new password or the secret; reveal whether an account exists; add a second way to reset (an app has no local password store, so there is nothing local to reset); treat `invalid_password` as `invalid_code` (the former keeps the code live).

## 10. Checking a client PR against this page

A client PR is conformant when each of these is true, and says where:

1. Presents its own login screen (Django's built-in auth machinery, its own branding) and never redirects a user to Agora to sign in.
2. Validates typed credentials with the password grant of section 3 from its **server**, with the `<app>-login` client; the secret is never in a browser, a log or the repo; reads the identity from `/userinfo/`; revokes the token; stores no refresh token and no password.
3. Treats the answers by section 3's table: `invalid_grant` is one generic message and no cache fallback, `invalid_client` is an operator alert and no fallback, only unreachable (refused, timeout, DNS, 5xx) is an outage.
4. Throttles its own form by client address and account before the call (Agora throttles per account only).
5. Creates no local user at sign-in, has no local grant or password editor, keys everything by `sub`, and starts its own session with `{sub, mode}`.
6. Authorizes with `node_id in rights[verb]` (and shows nothing to a user whose `tier` is empty) and reads no role key from `grants`.
7. Cache: the one apply rule of [sync-feed.md](sync-feed.md) for pulled and pushed pages (cursor row locked, `after == cursor`, STALE and GAP not applied, epoch and `head < cursor` reset, `version` refused when unknown), written by a separate sync process, read through a `SELECT`-only role.
8. Push receiver: the checklist of [sync-push.md](sync-push.md) section 11 (JWS verified with `exp` required, `200 {"cursor"}`, sessions ended on a pushed deactivation, reconcile pull on gap, silence and startup, freshness by the formula).
9. Silent cache authentication only on a real outage (section 6): the same form and no visible difference, no MFA step, the staleness limit by the formula (a failed back-channel call counts as an outage observation), throttle, constant-time check and a CSRF-protected form.
10. Back-channel calls go to the public issuer URL.
11. Forgot password works in place on its own login screen through section 9's three endpoints, from the server with the `<app>-login` client: one fixed confirmation sentence after *request*, one `invalid_code` message, `invalid_password` shows the validators' messages and keeps the code, no cache fallback, its own throttle by client address and account, the code and the new password never logged.
12. Any deviation (a role key, an extra claim needed, a different client kind) is raised on issue #8 or #34 first, because each is an Agora-side change.

`tools/check_consumer_contract.py` runs the redirect-flow checks of v2 (still registered), section 4 and section 5 (the feed fields the push relies on) against a live Agora with a client's own credentials (HTTP only, no database access), so it can be run from the client's side too. The push itself is Agora calling the consumer, so it is checked by the receiver's own tests against the reference consumer, and on a stack by `manage.py push_status`.

## 11. Where this is executed

`apps/oidc/tests/test_password_reset.py` runs section 9 as an app's server would call it: the three endpoints for a registered login client only (web, sync, unregistered, wrong-secret and credential-less callers refused), identical answers for known, unknown, deactivated and unentitled accounts, one outbox row and no mail sent from the request, a code that is single use, expiring, audience-bound, burned by wrong guesses and throttled, a refused password that keeps the code, and a completed reset that signs in with the new password only, and a non-POST answered with JSON `405`, `Allow: POST` and `Cache-Control: no-store`. `apps/accounts/tests/test_reset_concurrency.py` runs two overlapping requests and two overlapping completions (different audiences) on Postgres: the second waits on the account row, only the newer code stays usable, and both completions finish. `apps/oidc/tests/test_backchannel.py` runs the login model of section 3 as the app's server would call it: valid credentials accepted for a registered login client and the identity read from `/userinfo/`; invalid credentials, an unknown user, a deactivated user, a user with no role in the audience, an unregistered client and a wrong secret refused with one `invalid_grant` or `invalid_client`; the grant refused to web and sync clients; per-account throttling with its separate scope; revocation. `apps/oidc/tests/test_consumer_contract.py` runs the whole story for both audiences from the shipped declaration file (login clients included): discovery, the back-channel check against the cache, code + PKCE (superseded), claims, `/userinfo`, refresh, deactivation, the feed with credentials, cached login against the reference cache, the epoch reset, and (v2) a change and a deactivation delivered by push to the reference cache with no pull, from the shipped declaration file. It also fails when this page's claims example or role table drifts from the live issuer and catalog. The suite has no Moab or Canopy code in it; the reference cache (`ReferenceCache` in `apps/oidc/tests/support.py`) stands in for both.
