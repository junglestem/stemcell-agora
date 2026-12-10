# Identity sync feed: the cache-side contract (ruling 5)

Status: v1, implemented in K1 (`apps/oidc`); since issue #8 the feed is the **initial-sync and recovery** path, and changes arrive by **push** ([sync-push.md](sync-push.md), owner ruling Dec 8, 2026). Pages gained two fields (`after`, `policy`) and the apply rule below; nothing was removed. Audience: the Moab and Canopy cutover work, which builds the consuming side against this page. The whole consumer-facing surface (sign-in, claims, roles, this feed) is pinned on one page: [consumer-contract.md](consumer-contract.md).
Reference consumer: `ReferenceCache` in `apps/oidc/tests/support.py` (about thirty lines; the feed tests drive it, so this contract is executed, not just described).
The shapes quoted here are checked against the live feed by `apps/oidc/tests/test_docs.py`.

## What the feed is

Agora is the **only writer** of users, tenants, org nodes and grants. A client app (Moab, Canopy) keeps a **read-only local cache** of the part of that data it needs, filled by pulling this feed. The cache exists for two things: authorization claims for sessions the client has already established, and, during an Agora outage, signing users in without Agora (ruling 5a), silently, through the same login screen the app always shows ([consumer-contract.md](consumer-contract.md) section 6).

- One-directional: nothing a client sends changes Agora. The only write path into the cache is the sync worker.
- Two paths, one page. Changes are **pushed** to the consumer as they commit ([sync-push.md](sync-push.md)); this endpoint is **pulled** for the first fill, after a reset, to close a gap the push showed, and as a slow safety check. A pushed page and a pulled page have exactly the same shape, built by the same code, and are applied by the same rule (below). A client that was down catches up from its cursor by either path.
- Replay-safe: every page carries the **current** state of each entity that changed, never a delta of a delta, and a page is applied only when it follows the cache's own cursor, so applying a page twice, or an old page that was overtaken, changes nothing. There are no tombstones: users, tenants and nodes are deactivated (`is_active: false`), never deleted.
- Per audience: a feed client belongs to one audience module (`moab`, `canopy`). Each user row carries the audience's projection of the user's `tier` and `rights` (Option A, [schema/claims-v1.md](schema/claims-v1.md)): Canopy is shown the tenant owner and tenant administrator, view only; Moab every tier with read access, view only. Everyone else has `tier: ""`. The legacy `grants` map carries only that module's stored roles. Kernel roles (`agora.*`: tenant owner and admin, locations) never appear as role keys in any feed; their effect arrives as `tier` and `rights`.
- Not carried: locations. Agora is the system of record for them, but a location machine API is a later tier's work (K2/S5). A client that needs locations today does not get them from this feed.

## Endpoint and authentication

```
GET {issuer}/sync/v1/feed?after=<cursor>&limit=<n>
Authorization: Bearer <access token>
```

`{issuer}` is the stack's own Agora origin (`AGORA_ISSUER`, always `https://…jstem.io`). The token comes from the normal OIDC token endpoint with the **client-credentials** grant, using the `sync`-kind client declared for that audience (see [oidc-clients.md](oidc-clients.md)):

```
POST {issuer}/token/   grant_type=client_credentials  scope="sync:read sync:credentials"
```

| Scope | Releases |
| --- | --- |
| `sync:read` | tenants, nodes, users with identity and the effective **`tier` and `rights`** for the client's audience (and the legacy `grants`). Required. |
| `sync:credentials` | additionally `password_hash`, and only for users who are active, have at least one grant in the client's audience, and have a usable password. Everyone else gets `null`. |

Declare the credential scope only for a client that implements cached login. A client that omits it never holds a hash. Access tokens live minutes (`OIDC_TOKEN_SECONDS`, default 300): fetch a fresh one when the feed answers 401, do not cache one past its `expires_in`.

Errors: `401` (`invalid_token`) bad or expired token; `403` (`insufficient_scope`) the token is valid but its client is not a sync client; `400` (`invalid_request`) a malformed or negative `after`, or a non-integer `limit`. Responses are `Cache-Control: no-store`. `limit` is clamped to 1..500.

## Response (version 1)

<!-- feed-example -->
```json
{
  "version": 1,
  "issuer": "https://agora.acme.jstem.io",
  "audience": "moab",
  "epoch": "6f1d2c1e-0b7a-4f0e-9d58-0c1a7f3f2a11",
  "after": 0,
  "head": 42,
  "next_cursor": 42,
  "has_more": false,
  "policy": {"cached_login_max_age_seconds": 28800},
  "tenants": [
    {"id": "f3a0…", "slug": "acme", "name": "Acme Foods", "is_active": true}
  ],
  "nodes": [
    {"id": "9b21…", "tenant": "f3a0…", "parent": null, "kind": "corporate", "name": "Acme Foods", "is_active": true},
    {"id": "d2a8…", "tenant": "f3a0…", "parent": "9b21…", "kind": "company", "name": "Eagle Foods", "is_active": true},
    {"id": "c47e…", "tenant": "f3a0…", "parent": "9b21…", "kind": "site", "name": "Boise plant", "is_active": true},
    {"id": "e91b…", "tenant": "f3a0…", "parent": "d2a8…", "kind": "site", "name": "Eagle dock", "is_active": true}
  ],
  "users": [
    {
      "sub": "0c5e…",
      "email": "olive@acme.example",
      "name": "Olive Owner",
      "is_active": true,
      "tenants": ["f3a0…"],
      "grants": {},
      "tier": "tenant_owner",
      "rights": {"view": ["9b21…", "c47e…"]},
      "password_hash": "pbkdf2_sha256$1000000$…$…"
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `version` | Contract version. A client must refuse a version it does not know rather than guess. |
| `issuer`, `audience` | Echo of the stack's issuer and the caller's audience. Check `issuer` equals the configured one. |
| `epoch` | Identity of this feed's history: a UUID created with the feed tables, and replaced by `resync_feed --new-epoch` (run after restoring Agora's database from a backup). |
| `after` | The position this page follows: the `after` parameter the pull was sent with, or, in a push, the cursor the consumer last reported. The page covers the changes in `(after, next_cursor]`. A page is applied only if `after` equals the cache's cursor (the apply rule below). |
| `head` | The newest change position when the page was built. |
| `next_cursor` | Position of the last change included in this page (equals `after` for an empty page). Send it back as `after`. |
| `has_more` | `next_cursor < head`: pull again immediately. |
| `policy` | Settings the consumer follows, provisioned on Agora per deployment. Today one: `cached_login_max_age_seconds` (default 28800, eight hours), the longest a cache may go without being confirmed current before cached login is refused (see Cached login). Present in every page; use the value of the last page applied. |
| `tenants[]` | Each tenant object is `{id, slug, name, is_active}`. An `is_platform` flag existed in early builds and was removed with the in-app platform layer (stemcell-agora#21): a client that cached it should drop the column (a missing flag means false). |
| `tenants[]`, `nodes[]`, `users[]` | Current state of each entity that changed in this page. A user row appears when that user's identity, membership or grants changed, **or when a node or tenant that affects their reach changed**. Absence of a row means "unchanged", never "removed". |
| `users[].sub` | The stable user id, the OIDC `sub`. Key the cache by it; email can change. |
| `users[].tenants` | Active tenant memberships (ids). Empty for an inactive user. |
| `users[].tier` | The highest tier the user holds (`tenant_owner`, `tenant_admin`, `site_manager`, `site_user`; client side `client_manager`, `client_site_user`), or `""` (empty) when this audience does not reach the user (always empty for an inactive user). Same builder as the ID token ([schema/claims-v1.md](schema/claims-v1.md)). |
| `users[].rights` | `{verb: [node ids]}` for `view`, `update`, `create`, `delete`: **effective and already expanded** for this audience (a right held at a corporate node appears at every active site below it; tenant-wide read and the client read-only cut-down applied). Both audiences are shown `view` only, so a write verb never appears. `{}` when `tier` is `""`. |
| `users[].grants` | Legacy: `{role key: [node ids]}`, the audience's own stored `canopy.*` / `moab.*` roles, expanded. Nothing grants those roles any more and they confer nothing; do not authorize from them. Empty for an inactive user. |
| `users[].password_hash` | Django `pbkdf2_sha256$iterations$salt$hash`, or `null` (see the scopes above). |
| `nodes[].kind` | `corporate` (the tenant company, the root), `company` (a client company, directly under the root) or `site`. `parent` is `null` for the root. A `site` whose parent is the root is a tenant site; a `site` whose parent is a `company` is a client site. The tree is three levels (root, company or tenant site, client site). A client treats an unknown future kind as a plain node and walks `parent`, never the kind. Added with the permissions model (stemcell-agora#48); additive, no existing field changed. |

Authorization in the client is a string match: `node_id in rights[verb]`. **A client never walks the tree and never expands inheritance itself.** The `nodes` and `tenants` tables exist for names and display, and for the client's own data scoping (for example "this record belongs to site X").

## The one apply rule, and the pull loop

**Every page, pulled or pushed, goes through one function.** It runs in one database transaction that locks the sync-state row (so a push and a pull that meet cannot interleave):

```
apply(page):                                   # one transaction, sync_state row locked
    if epoch is set and page.epoch != epoch:                RESET
    elif page.after > cursor:                               GAP    # apply nothing; reconcile
    elif page.after < cursor:                               STALE  # apply nothing: a duplicate or an overtaken page. NOT a reset.
    elif page.head < cursor:                                RESET  # follows our cursor, yet Agora's head is behind it: an unannounced restore
    else:                                                          # page.after == cursor
        upsert every tenant, node, user in the page (by id / sub)
        epoch = page.epoch; cursor = page.next_cursor; policy = page.policy

RESET = discard the page; DELETE the whole cache; cursor = 0; epoch = none
```

The pull loop is this function in a loop. It is the **initial sync and recovery** path:

```
state:  cursor (int, starts 0), epoch (string or none)

pull():                                         # at startup (initial sync), after a reset or a gap, and as a slow safety check
    loop:
        page = GET feed?after=cursor&limit=500
        result = apply(page)
        if result == RESET: continue            # pull again from zero
        if not page.has_more or the cursor did not move: return
```

Rules that make this safe:

1. **The cursor and the rows commit together.** A crash between them would lose a page or replay it; replay is harmless (STALE), loss is not.
2. **A page is applied whole or not at all.**
3. **A page applies only when `after == cursor`.** A pull always sends `after=cursor`, so it applies unless a push got there first (then it is STALE and the pull simply ends). A push whose `after` is ahead of the cursor is a GAP: the consumer missed something, so it applies nothing and reconciles ([sync-push.md](sync-push.md), section 6). This replaces v1's "cursor = max(cursor, next_cursor)", which would let a delayed page that still shows a revoked user as active undo the page that revoked them.
4. **Epoch change or `head < cursor` means start over**, with the second tested only for a page that follows the cursor exactly. The first is how Agora announces a new history on purpose (a restore, a rebuild); the second catches a restore nobody announced when the feed positions went backwards past the cache. Silently continuing would leave the cache ahead of, or different from, Agora. The reset costs one full pull; it is rare and automatic. STALE is decided **before** the head test, because an old page's `head` is naturally behind the cursor and must never wipe a cache.
5. **Order is commit order.** Positions are handed out in the order changes committed (Agora serializes feed writes with a transaction advisory lock), so a cursor can never skip a change that was slow to commit.
6. **The first pull is a full pull** (`after=0`), and so is the first pull after any reset. At the sizes in play (tens of tenants and sites, hundreds of users) that is a few pages.

**When to pull.** Not on an interval to learn changes (the push does that). Pull: once at startup (initial sync); on a RESET; on a GAP; after three heartbeat intervals of push silence; and as a safety reconcile every 15 minutes (tunable by the owner) that checks nothing moves. Plus, optionally, one pull when a user signs in (ignore failure). The five triggers and what to do on an outage are in [sync-push.md](sync-push.md), section 6. The interval is no longer the revocation window: the push is.

## The cache: tables and who may write them

The cache is local tables in the client's own database. Suggested shape (names are the client's choice):

| Table | Key | Columns |
| --- | --- | --- |
| `identity_tenant` | `id` | slug, name, is_active |
| `identity_node` | `id` | tenant_id, parent_id, kind, name, is_active |
| `identity_user` | `sub` | email (lower-case, indexed), name, is_active, password_hash (nullable), tenants (array or join table), tier (string, empty when not reached), rights (JSON), grants (JSON, legacy) |
| `identity_sync_state` | single row | cursor, epoch, `max_age_seconds` (from `policy`), `last_synced_at`, `outage_since`, `outage_duration`, `reconcile_needed`, last_error |

**Read-only means enforced, not intended.** S0 proved the shape: the client's web process connects with a database role that has `SELECT` only on these tables, and a separate sync process connects as the writer role. A web-process bug or an injection then cannot mint a user or a grant. The client has **no local user table, no `django.contrib.auth` users, and no local grant editor**: a session identifies a `sub`, and everything else is read from the cache or, for the sign-in itself, from `/userinfo/`. The app's login runs on Django's built-in auth machinery over this cache (a backend whose user object is keyed by `sub`), never on a backend that creates users on first login (`mozilla-django-oidc`'s default does): that is the write path ruling 5 forbids.

## Cached login (ruling 5a): signing in when Agora is down

Normal sign-in is the app's own login screen validating the typed credentials against Agora back-channel (the password grant of [consumer-contract.md](consumer-contract.md) section 3). Only when Agora is **unreachable** (connection refused, timeout, or 5xx from the issuer; a 4xx such as `invalid_grant` is Agora answering, not an outage) does the app authenticate against its cache instead, **silently** (the same form and no visible difference; no MFA step in this mode), and only if `sync:credentials` is in use:

```
cached_login(email, password):
    if age(now) > policy.cached_login_max_age_seconds:  refuse                   # fail closed on a cache that is reachable but unsynced
    throttle(email, client_ip)                                                   # an outage login form is a brute-force target
    user = identity_user where email == lower(strip(email))
    hash = user.password_hash if user else DUMMY_PBKDF2_HASH                    # equal work for unknown emails
    ok = constant-time PBKDF2 check(password, hash)
    require ok and user and user.is_active and user.password_hash and user.tier != ""   # reach, never "grants is non-empty"
    session = {sub: user.sub, mode: "cache"}                                     # claims are re-read from the cache on every request
```

- Verify with Django's `check_password` or an equivalent PBKDF2-SHA256 implementation. **PBKDF2-SHA256 is the only algorithm Agora issues** (its hashers are pinned), so a client needs no other. If the iteration count in a hash exceeds what the client is willing to spend, refuse the hash rather than skip the check.
- A user the app's audience does not reach (`tier: ""`) has `password_hash: null`, which is why they cannot cached-login: they were never entitled to the app.
- Cache-mode sessions re-read the cache on every request, so a deactivation or revocation that has synced takes effect at the next request. So do sessions that began with a back-channel validation: both identify a `sub` and nothing else, and the app holds no token for either.
- **The freshness limit** is the owner's (ruling of Dec 8, 2026): **8 hours by default**, provisioned on Agora per deployment (`CACHED_LOGIN_MAX_AGE_SECONDS`) and carried in every page as `policy.cached_login_max_age_seconds`. It counts **reachable-but-unsynced time only**: `age = (outage_since or now) - last_synced_at - outage_duration`, so the clock is **suspended while Agora is unreachable** (an outage never locks anyone out) and freshness evaluation resumes from the first contact after restoration. The exact rule, what counts as contact, and its application to existing cache-mode sessions are in [sync-push.md](sync-push.md), section 8. The client should expose `age` to its operators.
- Keep CSRF protection and the same login throttle on this form. Do not log the password or the hash. A password changed at Agora during an outage is not in the cache yet: the last synced hash rules until the cache catches up.

## Limits that are inherent to the design (do not engineer around them silently)

- **Sync-lag revocation window.** A deactivation that has not yet reached the cache when Agora goes down still lets that user sign in from the cache. Online, a deactivation is **pushed** and takes effect in seconds ([sync-push.md](sync-push.md), section 7); the token lifetime (minutes) is only the backstop for a broken push path; in an outage a change cannot be heard at all, so the window is whatever had not synced when Agora went away, however long the cache then serves.
- **Credential data lives in every cache.** An app compromise exposes the hashes of users entitled to that app (not of anyone else, and never plaintext). Hence the separate scope, the active-and-entitled filter, and the read-only database role. A client that does not implement cached login should not request `sync:credentials`.
- **The feed is only as honest as Agora's write path.** Agora enforces it in the database: triggers record a feed change for every write to a user's identity columns, a membership, a grant, a tenant or a node, whichever code made the write. `last_login` is deliberately not a trigger column.
- **No location data** in this feed (see above).
- The change log is not pruned in K1, so a client that was away for any length of time simply catches up from its cursor.

## Operating notes for Agora's side

- `manage.py resync_feed` re-announces every tenant, node and user at new positions (safe any time; caches converge on their next push or pull). **After restoring Agora's database from a backup, run `manage.py resync_feed --new-epoch`**: it also starts a new feed history, so every cache discards what it holds and re-pulls from zero. Without it, a cache could keep users that the restored database never had. The automatic `head < cursor` rule is only a backstop for a restore nobody announced, and it cannot catch a cache that happened to be behind the restored head.
- A new sync client is a declaration in the stack's clients file ([oidc-clients.md](oidc-clients.md)): `kind = "sync"`, `audience = "moab"`, scopes within `sync:read` and `sync:credentials`, and optionally `push_url` to subscribe it to pushed changes ([sync-push.md](sync-push.md)); the push worker is `manage.py push_changes`.
