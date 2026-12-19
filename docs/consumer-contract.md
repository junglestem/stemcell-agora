# Consumer contract v3: Moab and Canopy as clients of Agora

Moab and Canopy share Agora’s identity store in the consolidated deployment. The identity feed and push delivery were retired in issue #155. The protocol below covers registered OIDC clients.

## 1. Endpoints

`{issuer}` is the stack's own Agora origin, `https://agora.<stack>.jstem.io`, a bare origin and the OIDC `iss`. Everything is at the root.

| What | Where | Notes |
| --- | --- | --- |
| Discovery | `GET {issuer}/.well-known/openid-configuration` | `issuer` must equal the configured one. Advertises exactly: response type `code`, grant types (`authorization_code`, `refresh_token`, `client_credentials`, `password`), ID token alg `RS256`, PKCE `S256`, client auth `client_secret_post` and `client_secret_basic`, scopes, claims. |
| Signing keys | `GET {issuer}/.well-known/jwks.json` | RS256, `kid`. During a key rotation two keys are published. Refetch on an unknown `kid`. |
| Token | `POST {issuer}/token/` | **`password` (login clients only): the back-channel credential check of section 3, the sign-in path.** Also `client_credentials` (sync clients only: reference data) and, for the superseded redirect flow, `authorization_code` and `refresh_token` (web clients only). |
| UserInfo | `GET {issuer}/userinfo/` with the user's access token | The identity the credentials belong to: `sub`, `email`, `name`, `grants`, `tier`, `rights` (section 4). |
| Revoke | `POST {issuer}/revoke_token/` | The login client revokes the token it was given once it has read the identity. |
| Authorize | `GET {issuer}/authorize/` | The superseded redirect flow (web clients; section 2). **Not the sign-in path**: an app never sends a user here. code + PKCE **S256 only**; `prompt=login`, `prompt=none`, `max_age`; success and error redirects carry `iss` (RFC 9207). |
| Reference data: units, containers, patterns | `GET {issuer}/sync/v1/reference/units` with a sync client's token (`sync:read`) | [units.md](units.md). Whole document, `ETag`/`If-None-Match`, read-only; Agora authors, the consumer reads. |

Not mounted, so do not build on them: introspection, device flow, RP-initiated logout, dynamic registration, DOT's management UI. Agora's own `/login/` is for Agora; an app does not post to it.

## 2. The registrations

Declared in the stack's clients file; the ready-to-copy declaration is [`deploy/oidc-clients.example.toml`](../deploy/oidc-clients.example.toml) (replace `<stack>`). Mechanics, secrets and rotation: [oidc-clients.md](oidc-clients.md).

| `client_id` | kind | audience (roles issued) | grant | scopes | redirect URI |
| --- | --- | --- | --- | --- | --- |
| `canopy-login` | login | `canopy` | `password` | `openid profile email` | none |
| `canopy` | web | `canopy` | `authorization_code` | `openid profile email` | `https://canopy.<stack>.jstem.io/oidc/callback/` (superseded, below) |
| `moab-login` | login | `moab` | `password` | `openid profile email` | none |
| `moab` | web | `moab` | `authorization_code` | `openid profile email` | `https://moab.<stack>.jstem.io/oidc/callback/` (superseded, below) |

- **The `login` client is the app's sign-in.** Its secret lives in the app's server environment and is used only by the app's server, in the back-channel call of section 3; it never reaches a browser. A login client takes no redirect URI and can ask only for `openid profile email`. **It is the only kind that may use the password grant**: Agora's token endpoint refuses that grant to a web client, a sync client and an unregistered client alike (section 8), so a registration, not a configuration flag, is the restriction. (RFC 9700 says the password grant must not be used; it is on here by the owner's ruling of Dec 9, 2026, and for registered login clients only.)
- All four are **confidential** clients: the secret goes in the app's own environment from the vault, `OIDC_CLIENT_SECRET_<ID>` on Agora's side (`OIDC_CLIENT_SECRET_CANOPY_LOGIN`, `…_CANOPY`, `…_MOAB_LOGIN`, `…_MOAB`), the same value in the app (the app's own variable names are its choice). Agora stores only a hash.
- A login or web client can never ask for the reference scope, and a sync client can never obtain a user token. The audience is fixed by the registration: a login client for `canopy` is told only what Canopy may see (its `tier` and `rights`, and its own stored `canopy.*` roles in the legacy `grants`), whatever the user holds elsewhere, and Agora refuses a user the audience does not reach (`tier` empty, section 4; section 3).
- **The redirect flow is superseded, not yet removed.** The `web` clients and `/authorize/` are still registered and mounted so nothing breaks, but no app signs a user in through them and a conformant app does not. Retiring them is a follow-up for the owner (issue #34). If an app still mounts `/oidc/callback/`, that path remains the registered one (redirect URIs are exact; a mismatch is an error page, never a redirect).
- Every client is first party: no consent screen.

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
   | `400 invalid_grant` | Refused. **One answer for every reason**: wrong password, unknown email, deactivated user, not in this app's reach, too many recent failures (below). Agora never says which. | Show the form again with **one generic message** (do not say which part was wrong or that the account is locked). |
   | `401 invalid_client` | The app's own configuration: unknown client id or wrong or rotated secret. Not the user's fault, and Agora answered. | Fail the sign-in with a generic "sign-in is unavailable" and alert the operators. |
   | `400 unauthorized_client`, `invalid_scope`, `invalid_request` | A bug in the app's call (wrong client kind, scope outside `openid profile email`, empty field). | As `invalid_client`. |
   | connection refused, timeout, DNS failure, `5xx` | Agora is unreachable. | Show that sign-in is unavailable. |

2. **Read the identity.** `GET {issuer}/userinfo/` with `Authorization: Bearer <access_token>` returns `sub`, `email`, `name`, `grants`, `tier` and `rights` (section 4). DOT issues **no ID token** for this grant, so there is no ID token to verify: the identity comes from Agora's own response to your own authenticated call over TLS. Then `POST {issuer}/revoke_token/` for the token (the app has no further use for it; the session is the app's own, step 4). A failure to revoke is harmless (the token lives `OIDC_TOKEN_SECONDS`, 300 by default) and is not a sign-in failure. The refresh token that comes with it is **not used**: do not store it.
3. **Resolve the identity by `sub`.** Read `tier` and `rights` from `/userinfo/` for sign-in. The app’s session identifies the user by `sub`.
4. **Start the app's own local session** with Django's `login()` (the session key is cycled). It is a session of `{sub, mode: "agora"}`. From here the session is the app's: its lifetime, its idle rules and its logout are the app's own, signing out of one app signs out of that app only, and Agora holds no session for it.

**Throttling.** Agora counts failed validations **per account** (default 8 failures in 15 minutes, `AGORA_LOGIN_MAX_FAILURES` and `AGORA_LOGIN_WINDOW_SECONDS`, the same limits as its own login) and then refuses that account at the back-channel with the ordinary `invalid_grant` **even for the right password**, until the window passes; a success clears the account's count. It cannot count per client address, because every call comes from the app's server: so **the app must throttle by the real client address (and by account) on its own form**, in front of the call, and must not forward a user's attempts faster than that. Back-channel failures and Agora's own login failures are counted separately and do not lock each other out. Rate limiting by address is the app's; locking an account is Agora's.

**What the app must not do:** put the login client's secret anywhere a browser can read it; call the token endpoint from the browser; log the password, the secret or the access token; treat any 4xx as an outage; follow redirects on the token endpoint.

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
- **Entitlement is reach.** A user is entitled to an app (back-channel password check, password reset) exactly when `tier` is not empty for it. An empty `grants` does not withhold it.
- `grants` (`{role key: [node ids]}`, expanded, the audience's own roles only) is **legacy**: the `canopy.*` / `moab.*` rows stored before Option A. Nothing can grant them now and they confer nothing; do not authorize from them.

The legacy role keys, fixed by the central catalog (`apps/access/catalog.toml`, a repo file changed by pull request), that can still appear in `grants`:

| Audience | Role keys | Basis |
| --- | --- | --- |
| `canopy` | `canopy.admin`, `canopy.manager`, `canopy.viewer` | Stored rows only (superseded by `tier` and `rights`; nothing grants them). Canopy's *corporate* flag was never a role: it is the node a grant sits on. |
| `moab` | `moab.operator`, `moab.viewer` | Stored rows only (superseded by `tier` and `rights`; nothing grants them). Moab has no anonymous key; the public kiosk view is gone. |

`moab.owner` was removed (stemcell-agora#145). It is not in the catalog, nothing grants it, and migration `access.0005` deletes grants of it. It does not appear in `grants`.

A change to a role key is a change to the catalog first. Tenant-administration and locations roles (`agora.*`) never appear in any token; their effect arrives as `tier` and `rights`.

## 7. Back-channel calls and hosts

Call `/token/` (the login check included), `/userinfo/`, `/revoke_token/`, the JWKS at the **public issuer URL** (`https://agora.<stack>.jstem.io`). Do not use a stack-internal address: Agora's `ALLOWED_HOSTS` holds the issuer host only (plus Render's own), so a request arriving with any other `Host` is refused with `400` (verified against a production-posture run). The `iss` claim and every endpoint in discovery are the public ones whichever address was used. Verify TLS. Do not follow redirects on the token endpoint.

## 8. What the client will see

| Where | Response | Meaning |
| --- | --- | --- |
| `/token/` (password) | `200` + `access_token` | Credentials valid for a user holding a role in this client's audience. Read `/userinfo/`. |
| `/token/` (password) | `400 invalid_grant` | Credentials refused: wrong, unknown, deactivated, not in this audience's reach, throttled, or a client that is not a login client. |
| `/token/` (password) | `401 invalid_client` | Unknown client id, or wrong or rotated secret. A deployment bug, not the user's. |
| `/token/` (password) | `400 invalid_scope` | A scope outside `openid profile email` (a login client can never ask for the reference scope). |
| `/token/` (other grants) | `400 invalid_grant` / `unauthorized_client` | A login client used another grant, or another kind used the password grant. A bug in the call. |
| `/userinfo/` | `401` | Expired or revoked token. Repeat the sign-in. |
| anything | connection error, timeout, `5xx` | Agora is down: the outage path (section 8). |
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

Any `4xx` other than the `401` above is Agora answering, never an outage. If Agora is **unreachable**, the app shows its one generic "could not complete that right now, try again later" message: the reset can be retried when Agora is reachable.

**What the app shows.** After *request*, always the same sentence whatever happened: "If that address belongs to an account that can use <App>, a code is on its way." Never say whether the account exists. For `invalid_code`, one sentence ("That code did not work. Check it, or ask for a new one."): expired, spent, wrong, someone else's and too-many-tries are one answer by design.

**The code and its limits** (so a screen's copy can be honest): it lives **30 minutes** (`AGORA_RESET_CODE_MINUTES`), works **once**, and **dies after 5 wrong guesses**; a new *request* voids the earlier code for that app, and two requests that overlap still leave only the newer code usable. Agora also throttles per account (the same 8-in-15-minutes limits as sign-in, separate counters for requests and for guesses) and, as at sign-in, **cannot throttle by client address** because every call comes from the app's server: **the app must throttle by the real client address (and by account) on its own form** before it calls Agora, and must not forward a person's attempts faster than that. A blocked account gets the ordinary answers (`202` for *request*, `invalid_code` for the others, even for a right code), never a distinct "locked" one.

**What completing does.** Agora sets the password, ends every Agora browser session of that account, voids every other live code, and clears that account's failed-sign-in counts so a person is not locked out by their own earlier typos. It does not sign anyone in: the app sends the person to its own sign-in. An established session in an app is the app's own and ends by its own rules (section 3).

**Mail.** The code reaches the person **only** through Agora's transactional outbox: *request* commits one outbox row and returns; nothing is sent from the web request, and no SMTP credential exists on the web service. The outbox is drained by the worker (the owner's ruling on PR #36: mail is Huey's in every deployment; until the Huey worker lands in this repo the drain is the existing `send_outbox` command, which this feature neither adds to nor bypasses). Delivery is therefore asynchronous: the app's screen must not promise a delivery time. The code is stored only as a keyed hash and the mail body is scrubbed after it is sent.

**What the app must not do:** call these from a browser; log the code, the new password or the secret; reveal whether an account exists; add a second way to reset (an app has no local password store, so there is nothing local to reset); treat `invalid_password` as `invalid_code` (the former keeps the code live).

## 10. Checking a client PR against this page

A client PR is conformant when each of these is true, and says where:

1. Presents its own login screen (Django's built-in auth machinery, its own branding) and never redirects a user to Agora to sign in.
2. Validates typed credentials with the password grant of section 3 from its **server**, with the `<app>-login` client; the secret is never in a browser, a log or the repo; reads the identity from `/userinfo/`; revokes the token; stores no refresh token and no password.
3. Treats the answers by section 3's table: `invalid_grant` is one generic message, `invalid_client` is an operator alert, only unreachable (refused, timeout, DNS, 5xx) is an outage.
4. Throttles its own form by client address and account before the call (Agora throttles per account only).
5. Creates no local user at sign-in, has no local grant or password editor, keys everything by `sub`, and starts its own session with `{sub, mode}`.
6. Authorizes with `node_id in rights[verb]` (and shows nothing to a user whose `tier` is empty) and reads no role key from `grants`.
7. Back-channel calls go to the public issuer URL.
8. Forgot password works in place on its own login screen through section 9's three endpoints, from the server with the `<app>-login` client: one fixed confirmation sentence after *request*, one `invalid_code` message, `invalid_password` shows the validators' messages and keeps the code, its own throttle by client address and account, the code and the new password never logged.
9. Any deviation (a role key, an extra claim needed, a different client kind) is raised on issue #8 or #34 first, because each is an Agora-side change.

## 11. Where this is executed

- `apps/oidc/tests/test_backchannel.py` checks the password grant, audience reach, throttling and token revocation.
- `apps/oidc/tests/test_password_reset.py` and `apps/accounts/tests/test_reset_concurrency.py` check reset coordination and overlapping requests.
- `apps/oidc/tests/test_consumer_contract.py` checks discovery, both sign-in flows, claims, refresh and deactivation against the shipped declaration.
- `tools/check_consumer_contract.py` checks the issuer over HTTP with registered client credentials.
