# Consumer contract v1: Moab and Canopy as clients of Agora

Status: v1, Agora side built and verified (issue #8). Audience: the Canopy-side PR (a client seat, building now) and the Moab cutover (paused by the owner; its client is registered, nothing is built in stemcell-moab). This page is the one place a client PR is checked against. It summarizes and pins; the normative details live in the pages it links, and the tests named at the end execute it.

Roles in the design (ruling 5, Dec 7, 2026): **Agora is the master and the only writer** of users, roles, grants and passwords. A client authenticates against Agora, holds a **read-only cache** of identity that it fills by pulling a feed, and falls back to that cache when Agora is unreachable. The cache is the backup desk: it keeps cached logins working through an outage. A client never creates a user, edits a grant or changes a password.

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
| Identity feed | `GET {issuer}/sync/v1/feed?after=<cursor>&limit=<n>` with a sync client's token | [sync-feed.md](sync-feed.md). |

Not mounted, so do not build on them: introspection, device flow, RP-initiated logout, dynamic registration, DOT's management UI.

## 2. The registrations

Declared in the stack's clients file; the ready-to-copy declaration is [`deploy/oidc-clients.example.toml`](../deploy/oidc-clients.example.toml) (replace `<stack>`). Mechanics, secrets and rotation: [oidc-clients.md](oidc-clients.md).

| `client_id` | kind | audience (roles issued) | scopes | redirect URI (exact match, https) |
| --- | --- | --- | --- | --- |
| `canopy` | web | `canopy` | `openid profile email` | `https://canopy.<stack>.jstem.io/oidc/callback/` |
| `canopy-sync` | sync | `canopy` | `sync:read sync:credentials` | none |
| `moab` | web | `moab` | `openid profile email` | `https://moab.<stack>.jstem.io/oidc/callback/` |
| `moab-sync` | sync | `moab` | `sync:read sync:credentials` | none |

- All four are **confidential** clients: the secret goes in the app's own environment from the vault, `OIDC_CLIENT_SECRET_<ID>` on Agora's side (`OIDC_CLIENT_SECRET_CANOPY`, `…_CANOPY_SYNC`, `…_MOAB`, `…_MOAB_SYNC`), the same value in the app (the app's own variable names are its choice). Agora stores only a hash.
- A web client can never ask for the feed scopes, and a sync client can never obtain a user token. The audience is fixed by the registration: a token issued to `canopy` carries only `canopy.*` roles, whatever the user holds elsewhere.
- **The callback path is a contract.** `/oidc/callback/` is what Agora registers. If Canopy's PR mounts it elsewhere, say so in that PR and the declaration changes first (redirect URIs are exact; a mismatch is an error page, never a redirect).
- Every client is first party: no consent screen.

## 3. Sign-in (what the web client does)

1. Redirect the browser to `/authorize/` with `response_type=code`, `client_id`, `redirect_uri` (the registered one), `scope=openid profile email`, `state`, `nonce`, `code_challenge` (S256 of a fresh verifier), `code_challenge_method=S256`. Optional: `prompt=login` or `max_age=<s>` for step-up (a sensitive action), `prompt=none` for a silent check.
2. On the callback, check `state`, and that `iss` (if present) equals the configured issuer. An `error` parameter is Agora answering (`login_required`, `access_denied`): it is **not** an outage.
3. `POST /token/` with the `code`, `code_verifier`, `redirect_uri` and the client credentials (basic auth or form post).
4. Verify the ID token: signature against the JWKS (RS256 only), `iss` equals the configured issuer, `aud` equals your `client_id`, `exp` (with at most a few seconds of clock leeway; tokens live minutes), `nonce` equals the one you sent.
5. The session identifies a **`sub`** and nothing else. Do not create a user on first login. Take `grants` from the verified claims; everything else (names of nodes, other users) comes from the feed cache.
6. Access and ID tokens live `OIDC_TOKEN_SECONDS` (300 by default). Refresh with the rotating refresh token before expiry, and **end the session when refresh answers `invalid_grant`**: that is how a deactivation or a revoked refresh token reaches an established session (online revocation latency is the token lifetime). Store the new refresh token each time; replaying an old one revokes the whole family.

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

A change to a role key is a change to the catalog first, and a breaking one for a client that matches on it. Platform and tenant-administration roles (`agora.*`) never appear in any token or feed.

## 5. The identity feed (what the cache does)

Pull-based, one-directional, replay-safe: [sync-feed.md](sync-feed.md) is normative, with the exact response (`version`, `issuer`, `audience`, `epoch`, `head`, `next_cursor`, `has_more`, `tenants`, `nodes`, `users`), the pull loop and the reset rule. In short:

- Get a token with `grant_type=client_credentials`, `scope="sync:read sync:credentials"`, as the sync client (`canopy-sync` / `moab-sync`). Fetch a fresh one on a 401; never keep one past its `expires_in`.
- Pull `after=<cursor>` until `has_more` is false. Apply each page **whole, in one transaction, together with the cursor**. Refuse a `version` you do not know; check `issuer` and `audience`. A changed `epoch`, or `head` below your cursor, means: discard the page, delete the whole cache, pull again from 0.
- No tombstones: users, tenants and nodes are deactivated (`is_active: false`), never deleted. A user row's absence means "unchanged".
- Interval 30 to 60 seconds, plus one pull when a user signs in (ignore its failure). The interval is the revocation window in an outage; do not lengthen it without an owner decision.
- **Push is not part of v1.** Issue #9's wording mentions "push-on-change"; Agora sends nothing to clients (it needs no client addresses and no delivery retries). Change reaches a client by its next pull. If the owner wants lower latency than the interval, it is a feed addition to be designed, not something to assume.
- The cache is read-only **in the database**: the web process connects with a `SELECT`-only role on the cache tables, and a separate sync process is the only writer. No local user model, no `django.contrib.auth` users, no local grant editor.
- Locations are not in the feed (a later tier).

## 6. Outage: cached login

Only when Agora is **unreachable** (connection refused, timeout, DNS failure, HTTP 5xx from the issuer) may the client offer its local login form, and only with `sync:credentials`. Any 4xx from Agora is Agora answering, not an outage. The cached login is exactly the procedure in [sync-feed.md](sync-feed.md) ("Cached login"): refuse when the cache is staler than the owner's limit, throttle, constant-time PBKDF2-SHA256 check against `password_hash` (a dummy hash for an unknown email), require `is_active` and a non-empty `grants` for this app, then a session of `{sub, mode: "cache"}` whose claims are re-read from the cache on every request. `password_hash` is `null` for anyone not entitled to the app, who therefore cannot cache-login.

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
5. Cache: the feed loop of [sync-feed.md](sync-feed.md) (cursor and rows in one transaction, epoch and `head < cursor` reset, `version` refused when unknown), written by a separate sync process, read through a `SELECT`-only role.
6. Cached login only on a real outage (section 6), with staleness limit, throttle, constant-time check and a CSRF-protected form.
7. Back-channel calls go to the public issuer URL.
8. Any deviation (callback path, a role key, an extra claim needed) is raised on issue #8 first, because each is an Agora-side change.

`tools/check_consumer_contract.py` runs sections 1, 3, 4 and 5 against a live Agora with a client's own credentials (HTTP only, no database access), so it can be run from the client's side too.

## 10. Where this is executed

`apps/oidc/tests/test_consumer_contract.py` runs the whole story for both audiences from the shipped declaration file: discovery, code + PKCE, claims, `/userinfo`, refresh, deactivation, the feed with credentials, cached login against the reference cache, and the epoch reset. It also fails when this page's claims example or role table drifts from the live issuer and catalog. The suite has no Moab or Canopy code in it; the reference cache (`ReferenceCache` in `apps/oidc/tests/support.py`) stands in for both.
