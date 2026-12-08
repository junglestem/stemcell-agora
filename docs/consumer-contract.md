# Consumer contract v2: Moab and Canopy as clients of Agora

Status: **v2**, Agora side built and verified (issue #8). v1 (PR #18) was pull-only; the owner ruled on Dec 8, 2026 that the change path is **push-on-change** ([sync-push.md](sync-push.md)) and that pull is for initial sync and recovery only. What changed from v1 is sections 3 (steps 5 and 6), 5, 6 and 9, plus two additions: the consumer's own push receiver in section 1 and the optional `push_url` in section 2. Sections 4, 7 and 8 are as they were. Audience: the Canopy-side PR (a client seat, building now) and the Moab cutover (paused by the owner; its client is registered, nothing is built in stemcell-moab). This page is the one place a client PR is checked against. It summarizes and pins; the normative details live in the pages it links, and the tests named at the end execute it.

Roles in the design (ruling 5, Dec 7, 2026): **Agora is the master and the only writer** of users, roles, grants and passwords. A client authenticates against Agora, holds a **read-only cache** of identity that Agora **pushes** changes into (and that it first fills, and reconciles, by pulling a feed), and falls back to that cache when Agora is unreachable. The cache is the backup desk: it keeps cached logins working through an outage. A client never creates a user, edits a grant or changes a password.

## 1. Endpoints

`{issuer}` is the stack's own Agora origin, `https://agora.<stack>.jstem.io`, a bare origin and the OIDC `iss`. Everything is at the root.

| What | Where | Notes |
| --- | --- | --- |
| Discovery | `GET {issuer}/.well-known/openid-configuration` | `issuer` must equal the configured one. Advertises exactly: response type `code`, ID token alg `RS256`, PKCE `S256`, client auth `client_secret_post` and `client_secret_basic`, scopes, claims. |
| Signing keys | `GET {issuer}/.well-known/jwks.json` | RS256, `kid`. During a key rotation two keys are published. Refetch on an unknown `kid`. |
| Authorize | `GET {issuer}/authorize/` | code + PKCE **S256 only**; `prompt=login`, `prompt=none` (answers `error=login_required` to an anonymous user), `max_age` (step-up). Success and error redirects carry `iss` (RFC 9207). |
| Token | `POST {issuer}/token/` | `authorization_code`, `refresh_token` (rotating; replay revokes the family), `client_credentials` (sync clients only). |
| UserInfo | `GET {issuer}/userinfo/` with the user's access token | Same claims as the ID token. |
| Revoke | `POST {issuer}/revoke_token/` | |
| Identity feed | `GET {issuer}/sync/v1/feed?after=<cursor>&limit=<n>` with a sync client's token | [sync-feed.md](sync-feed.md). Initial sync and recovery. |
| Identity push | `POST {push_url}` **on the consumer**, called by Agora | A signed feed page, [sync-push.md](sync-push.md). The consumer mounts the URL; Agora's declaration of the sync client names it (`push_url`). The change path. |

Not mounted, so do not build on them: introspection, device flow, RP-initiated logout, dynamic registration, DOT's management UI.

## 2. The registrations

Declared in the stack's clients file; the ready-to-copy declaration is [`deploy/oidc-clients.example.toml`](../deploy/oidc-clients.example.toml) (replace `<stack>`). Mechanics, secrets and rotation: [oidc-clients.md](oidc-clients.md).

| `client_id` | kind | audience (roles issued) | scopes | redirect URI (exact match, https) |
| --- | --- | --- | --- | --- |
| `canopy` | web | `canopy` | `openid profile email` | `https://canopy.<stack>.jstem.io/oidc/callback/` |
| `canopy-sync` | sync | `canopy` | `sync:read sync:credentials` | none (optional `push_url`, below) |
| `moab` | web | `moab` | `openid profile email` | `https://moab.<stack>.jstem.io/oidc/callback/` |
| `moab-sync` | sync | `moab` | `sync:read sync:credentials` | none (optional `push_url`, below) |

- All four are **confidential** clients: the secret goes in the app's own environment from the vault, `OIDC_CLIENT_SECRET_<ID>` on Agora's side (`OIDC_CLIENT_SECRET_CANOPY`, `…_CANOPY_SYNC`, `…_MOAB`, `…_MOAB_SYNC`), the same value in the app (the app's own variable names are its choice). Agora stores only a hash.
- A web client can never ask for the feed scopes, and a sync client can never obtain a user token. The audience is fixed by the registration: a token issued to `canopy` carries only `canopy.*` roles, whatever the user holds elsewhere.
- **The callback path is a contract.** `/oidc/callback/` is what Agora registers. If Canopy's PR mounts it elsewhere, say so in that PR and the declaration changes first (redirect URIs are exact; a mismatch is an error page, never a redirect).
- Every client is first party: no consent screen.
- **The push URL is a contract too.** A sync client subscribes by `push_url = "https://<app>.<stack>.jstem.io/sync/push/"` in the declaration (https, a DNS name under `.jstem.io`; [sync-push.md](sync-push.md) section 1). The example file has it commented out for both apps; the app's PR names the path it mounts, and the line is enabled when the receiver is deployed.

## 3. Sign-in (what the web client does)

1. Redirect the browser to `/authorize/` with `response_type=code`, `client_id`, `redirect_uri` (the registered one), `scope=openid profile email`, `state`, `nonce`, `code_challenge` (S256 of a fresh verifier), `code_challenge_method=S256`. Optional: `prompt=login` or `max_age=<s>` for step-up (a sensitive action), `prompt=none` for a silent check.
2. On the callback, check `state`, and that `iss` (if present) equals the configured issuer. An `error` parameter is Agora answering (`login_required`, `access_denied`): it is **not** an outage.
3. `POST /token/` with the `code`, `code_verifier`, `redirect_uri` and the client credentials (basic auth or form post).
4. Verify the ID token: signature against the JWKS (RS256 only), `iss` equals the configured issuer, `aud` equals your `client_id`, `exp` (with at most a few seconds of clock leeway; tokens live minutes), `nonce` equals the one you sent.
5. The session identifies a **`sub`** and nothing else. Do not create a user on first login. Take `grants` from the verified claims for the sign-in itself; once the cache holds the user, every later request reads `grants` from the cache, which the push keeps current. Everything else (names of nodes, other users) comes from the cache.
6. Access and ID tokens live `OIDC_TOKEN_SECONDS` (300 by default). Refresh with the rotating refresh token before expiry, and **end the session when refresh answers `invalid_grant`**: Agora revokes a deactivated user's refresh tokens, so this is the **backstop** that reaches an established session if the push path is down (latency: the token lifetime). The **primary** revocation path is the push: a pushed row for the user (inactive, or no role of this app) ends every session of that `sub` at once, and an established session is authorized from the cache's `grants`, not from the claims captured at sign-in ([sync-push.md](sync-push.md) section 7). Store the new refresh token each time; replaying an old one revokes the whole family.

## 4. Claims and roles

The ID token and `/userinfo` carry (full rules: [schema/claims-v1.md](schema/claims-v1.md)):

```json
{
  "sub": "0c5e5d3a-0b1d-4a52-9d6a-4f3c2b1a0e9d",
  "email": "olive@acme.example",
  "name": "Olive Owner",
  "grants": {"canopy.manager": ["9b21…", "c47e…"], "canopy.viewer": ["c47e…"]}
}
```

`grants` is `{role key: [node ids]}`, **already expanded** (a role held at the corporate node is listed at every active site below it) and restricted to the client's own audience. Authorization is a string match: **`node_id in grants[role]`**. A client never walks the tree or expands inheritance. `sub` is permanent; email can change.

Role keys are fixed by the central catalog (`apps/access/catalog.toml`, a repo file changed by pull request). The keys a client may see:

| Audience | Role keys | Basis |
| --- | --- | --- |
| `canopy` | `canopy.admin`, `canopy.manager`, `canopy.viewer` | Confirmed against Canopy's own roles (`apps/accounts/policy.py`: admin, manager, viewer). Canopy's *corporate* flag is not a role: it is the node a grant sits on. A grant at the corporate node reaches every site. |
| `moab` | `moab.owner`, `moab.operator` (and `moab.viewer`) | `owner` and `operator` are Moab's own roles. `moab.viewer` is an S0 placeholder Moab does not have; the Moab cutover confirms or removes it. Moab's `anonymous` kiosk view is local and has no key. |

A change to a role key is a change to the catalog first, and a breaking one for a client that matches on it. Tenant-administration and locations roles (`agora.*`) never appear in any token or feed.

## 5. The identity cache: push for change, pull for initial sync and recovery

One-directional, ordered, replay-safe. [sync-push.md](sync-push.md) is normative for the push and the gap rules; [sync-feed.md](sync-feed.md) for the page shape, the apply rule and the pull. In short:

- **Changes are pushed.** Agora POSTs a signed feed page to the consumer's `push_url` as each change commits, and a heartbeat (an empty page) every 60 s when idle. The body is a JWS (RS256, the issuer's key); the consumer verifies it (including `exp`: some libraries skip it unless it is listed), applies the page, and replies `200 {"cursor": <its cursor>}`. Agora's next push starts at that cursor.
- **One apply rule** for pushed and pulled pages, in one transaction with the cursor row locked: apply only when `page.after == cursor`; `after` below the cursor is STALE (ignore), above is a GAP (apply nothing, reconcile); a changed `epoch`, or a page that follows the cursor yet has `head` below it, is a RESET (delete the cache, start from 0). Refuse a `version` you do not know; check `issuer` and `audience`.
- **A gap is detectable and recoverable.** Every page names the position it follows (`after`) and Agora's `head`; the consumer sees a gap from `after` beyond its cursor, a `head` it stays behind, or **three heartbeat intervals of silence**. Recovery is a pull from the cursor (and the reply cursor alone also makes Agora send the missing range again).
- **Pull is initial sync and recovery**, not the change path: at startup, after a RESET or GAP or silence, and as a safety reconcile every 15 minutes. Get a token with `grant_type=client_credentials`, `scope="sync:read sync:credentials"` as the sync client (`canopy-sync` / `moab-sync`); fetch a fresh one on a 401. Pull `after=<cursor>` until `has_more` is false.
- No tombstones: users, tenants and nodes are deactivated (`is_active: false`), never deleted. A user row's absence means "unchanged".
- **Revocation** is the push: a user row that is inactive, or has no role of the app, ends every session of that `sub` at once; a changed `grants` applies to the next request ([sync-push.md](sync-push.md) section 7). Refresh answering `invalid_grant` remains the backstop.
- The cache is read-only **in the database**: the web process connects with a `SELECT`-only role on the cache tables, and a separate sync process is the only writer (the push receiver writes through it, never through the web role). No local user model, no `django.contrib.auth` users, no local grant editor.
- Locations are not in the feed (a later tier).

## 6. Outage: cached login

Only when Agora is **unreachable** (connection refused, timeout, DNS failure, HTTP 5xx from the issuer) may the client offer its local login form, and only with `sync:credentials`. Any 4xx from Agora is Agora answering, not an outage. The cached login is exactly the procedure in [sync-feed.md](sync-feed.md) ("Cached login"): refuse when the cache is staler than the owner's limit (**8 hours of reachable-but-unsynced time by default, provisioned on Agora and carried in every page as `policy.cached_login_max_age_seconds`; the clock is suspended while Agora is unreachable**, so an outage never locks anyone out: [sync-push.md](sync-push.md) section 8), throttle, constant-time PBKDF2-SHA256 check against `password_hash` (a dummy hash for an unknown email), require `is_active` and a non-empty `grants` for this app, then a session of `{sub, mode: "cache"}` whose claims are re-read from the cache on every request. `password_hash` is `null` for anyone not entitled to the app, who therefore cannot cache-login.

Local auth in the client that remains is the **break-glass** path of the suite standard, not the normal sign-in path after cutover.

## 7. Back-channel calls and hosts

Call `/token/`, `/userinfo/`, the JWKS and the feed at the **public issuer URL** (`https://agora.<stack>.jstem.io`). Do not use a stack-internal address: Agora's `ALLOWED_HOSTS` holds the issuer host only (plus Render's own), so a request arriving with any other `Host` is refused with `400` (verified against a production-posture run). The `iss` claim and every endpoint in discovery are the public ones whichever address was used. Verify TLS. Do not follow redirects on the token endpoint.

## 8. What the client will see

| Where | Response | Meaning |
| --- | --- | --- |
| `/authorize/` redirect | `error=login_required` (+ `state`, `iss`) | `prompt=none` with no session. Agora answered; not an outage. |
| `/authorize/` | an HTML error page, no redirect | unknown client, redirect URI mismatch, or a missing or non-S256 PKCE challenge. A configuration bug. |
| `/token/` | `400 invalid_grant` | bad or reused code, wrong verifier, revoked or replayed refresh token, deactivated user. End the session. |
| `/token/` | `401 invalid_client` | wrong client id or secret (a rotated secret not yet rolled into the app). |
| `/userinfo/`, feed | `401` | expired or revoked token: get a new one. |
| feed | `403 insufficient_scope` | the token's client is not a sync client. |
| feed | `400 invalid_request` | malformed `after` or `limit`. |
| anything | connection error, timeout, `5xx` | Agora is down: the outage path. |

## 9. Checking a client PR against this page

A client PR is conformant when each of these is true, and says where:

1. Verifies the ID token as in section 3 (RS256 only, `iss`, `aud`, `exp`, `nonce`, JWKS refetch on unknown `kid`) and uses PKCE S256.
2. Creates no local user at sign-in, has no local grant or password editor, and keys everything by `sub`.
3. Authorizes with `node_id in grants[role]` and uses only the role keys in section 4.
4. Ends the session when refresh answers `invalid_grant`; refreshes within the token lifetime.
5. Cache: the one apply rule of [sync-feed.md](sync-feed.md) for pulled and pushed pages (cursor row locked, `after == cursor`, STALE and GAP not applied, epoch and `head < cursor` reset, `version` refused when unknown), written by a separate sync process, read through a `SELECT`-only role.
6. Push receiver: the checklist of [sync-push.md](sync-push.md) section 11 (JWS verified with `exp` required, `200 {"cursor"}`, sessions ended on a pushed deactivation, reconcile pull on gap, silence and startup, freshness by the formula).
7. Cached login only on a real outage (section 6), with staleness limit, throttle, constant-time check and a CSRF-protected form.
8. Back-channel calls go to the public issuer URL.
9. Any deviation (callback path, a role key, an extra claim needed) is raised on issue #8 first, because each is an Agora-side change.

`tools/check_consumer_contract.py` runs sections 1, 3, 4 and 5 (the feed fields the push relies on) against a live Agora with a client's own credentials (HTTP only, no database access), so it can be run from the client's side too. The push itself is Agora calling the consumer, so it is checked by the receiver's own tests against the reference consumer, and on a stack by `manage.py push_status`.

## 10. Where this is executed

`apps/oidc/tests/test_consumer_contract.py` runs the whole story for both audiences from the shipped declaration file: discovery, code + PKCE, claims, `/userinfo`, refresh, deactivation, the feed with credentials, cached login against the reference cache, the epoch reset, and (v2) a change and a deactivation delivered by push to the reference cache with no pull, from the shipped declaration file. It also fails when this page's claims example or role table drifts from the live issuer and catalog. The suite has no Moab or Canopy code in it; the reference cache (`ReferenceCache` in `apps/oidc/tests/support.py`) stands in for both.
