# Identity push: the change path (issue #8, owner ruling Dec 8, 2026)

Status: v1 of the push, Agora side built and tested. Audience: the Canopy receiver (building now) and, later, Moab. This page is normative for the push and for how a consumer detects a gap; the feed it rides on is [sync-feed.md](sync-feed.md), and the whole consumer surface is summarized in [consumer-contract.md](consumer-contract.md). Where a rule here and a rule there differ, this page wins (both were changed together).

## The ruling, and what it changes

- **Push-on-change is the mechanism.** Agora pushes every identity change and every revocation to a registered consumer as it commits. It is less chatty than polling and it is what carries the revocation guarantee of issue #9.
- **Pull is for initial sync and recovery only.** `GET /sync/v1/feed` stays, unchanged in purpose: a consumer's first fill, a reset, a detected gap, and a slow safety check. It is **not** the change path: a consumer does not poll it on an interval to learn changes.
- **Outage never locks users out.** The cached-login age limit does not run while Agora is unreachable (see "Freshness" below). Since Dec 9, 2026 that cached login is **silent**: it is the fallback behind the app's own login screen, not a separate form ([consumer-contract.md](consumer-contract.md) section 6).

## The idea in one paragraph

A push is a **feed page** (the same shape and the same builder as the pull, so `apply(page)` is one function), signed by Agora and POSTed to the consumer. Every page names the position it follows (`after`) and the position it reaches (`next_cursor`). The consumer applies a page **only if `after` equals its own cursor**, and replies with its cursor. Agora's next push starts at the cursor the consumer reported. From that, in order: pushes arrive in order; a lost push is sent again; a duplicate or an overtaken push is ignored; a gap is visible in the page itself; and a consumer that was away is caught up by the stream without any pull.

## 1. Subscription

A subscription is a property of a **sync client**, declared where the client is declared (the stack's clients file; mechanics in [oidc-clients.md](oidc-clients.md)):

```toml
[[clients]]
id = "canopy-sync"
kind = "sync"
audience = "canopy"
scopes = ["sync:read", "sync:credentials"]
push_url = "https://canopy.<stack>.jstem.io/sync/push/"
```

- `push_url` is the **only** way to subscribe: no API, no registration call, no consumer-supplied address. The consumer's PR states the path it mounts; the declaration changes first (as for the callback path).
- Validated at declaration time, so a bad one fails the deploy: `https` only, a DNS name **under `.jstem.io`** (never an address, never `localhost`, never another domain: identity data, including password hashes, is not pushed outside the stack's own domain), a plain path, no credentials, query or fragment, at most 300 characters; on a `sync` client that holds `sync:read`.
- One subscription per sync client (the model is `PushEndpoint`, named so because the repo's anti-billing guard rejects the other word), so one per audience. Canopy and Moab are separate subscribers with separate streams and separate failures.
- The subscription carries what the feed carries for that client: only its audience's roles, and `password_hash` only if the client holds `sync:credentials`.
- Dropping `push_url` switches the subscription off; changing it keeps the consumer's cursor.
- Declare it **only when the receiver is deployed**: a subscription to a URL that does not answer is only failed deliveries (harmless, but noisy in `push_status`).

## 2. The request

```
POST {push_url}
Content-Type: application/jwt
<body: a compact JWS>
```

The body is a JWT signed with the issuer's key (RS256, the same key and `kid` as the ID tokens, published at `{issuer}/.well-known/jwks.json`). JWS header: `{"alg": "RS256", "kid": "…", "typ": "agora-push+jwt"}`. The `typ` keeps a push from being mistaken for an ID token, and the reverse.

<!-- push-example -->
```json
{
  "iss": "https://agora.acme.jstem.io",
  "aud": "canopy-sync",
  "iat": 1796717367,
  "exp": 1796717667,
  "jti": "5c45454c-798d-4edb-84c1-3d34c7904486",
  "heartbeat_seconds": 60,
  "page": {
    "version": 1,
    "issuer": "https://agora.acme.jstem.io",
    "audience": "canopy",
    "epoch": "6f1d2c1e-0b7a-4f0e-9d58-0c1a7f3f2a11",
    "after": 128,
    "head": 129,
    "next_cursor": 129,
    "has_more": false,
    "policy": {"cached_login_max_age_seconds": 28800},
    "tenants": [],
    "nodes": [],
    "users": [
      {
        "sub": "0c5e…",
        "email": "olive@acme.example",
        "name": "Olive Owner",
        "is_active": false,
        "tenants": [],
        "grants": {},
        "password_hash": null
      }
    ]
  }
}
```

| Claim | Meaning |
| --- | --- |
| `iss` | The issuer. Must equal the configured one. |
| `aud` | The **sync client's id** (`canopy-sync`), not the audience name. Must equal the consumer's own sync client id. |
| `iat`, `exp` | Issued at and expiry, five minutes apart (`PUSH_JWT_SECONDS`). |
| `jti` | A unique id per delivery attempt. Informational: replay is handled by the apply rule, not by remembering ids. |
| `heartbeat_seconds` | How often an idle consumer hears from Agora (default 60). The consumer's silence threshold is three of these. |
| `page` | A feed page, exactly as `GET /sync/v1/feed` returns it for the same range ([sync-feed.md](sync-feed.md) has every field), including `after` and `policy`. |

### What the consumer must verify, before it looks at `page`

1. The signature, **RS256 only**, against the JWKS (refetch once on an unknown `kid`; during a key rotation two keys are published).
2. `typ` is `agora-push+jwt`; `iss` equals the configured issuer; `aud` equals this consumer's sync client id.
3. **`exp` is present and in the future** (a few seconds of leeway at most). **Trap:** some JWT libraries only check the claims you list. With `jwcrypto`, `check_claims={"iss": …, "aud": …}` silently accepts an *expired* token; list `"exp": None` so it is required and checked. Whatever the library, test that an expired push is refused (`apps/oidc/tests/test_push.py` does).
4. `page.version` is one the consumer knows (1), `page.issuer` is the configured issuer, `page.audience` is its audience.

A push that fails any of these is `400`, changes nothing, and is logged (never the body: it can carry hashes). Cap the request body (Agora's largest push is about 100 users; 2 MB is generous) and answer anything but `POST` with `405`.

## 3. The one apply rule

The same function applies a pushed page and a pulled page. It runs in **one database transaction that locks the sync-state row**, so a push and a pull that meet cannot interleave:

```
apply(page):                                   # inside one transaction, cursor row locked
    if state.epoch is set and page.epoch != state.epoch:
        RESET                                  # a new feed history (restore, rebuild)
    elif page.after > state.cursor:
        GAP: apply nothing; mark reconcile_needed
    elif page.after < state.cursor:
        STALE: apply nothing (a duplicate, or a page that was overtaken); this is NOT a reset
    elif page.head < state.cursor:
        RESET                                  # follows our cursor exactly, yet Agora's head is behind it: an unannounced restore
    else:                                      # page.after == state.cursor
        upsert every tenant, node, user in the page (by id / sub)
        state.epoch = page.epoch; state.cursor = page.next_cursor
        state.policy = page.policy

RESET = discard the page, DELETE the whole cache, cursor = 0, epoch = none, reconcile_needed.
```

Why it is shaped this way (each clause answers a specific failure):

| Failure | What the rule does |
| --- | --- |
| A push is **lost** | Nothing arrives; Agora sees no reply, retries from the same cursor. Nothing is skipped. |
| A push arrives **twice** | The second has `after` below the cursor: STALE, ignored. |
| An **old push is delayed** and arrives after a newer one (it may still show a revoked user as active) | `after` below the cursor: STALE, ignored. It can never undo a newer change. (A rule of "apply the rows, the cursor takes the max" would let it.) |
| A consumer **missed** a push but later pushes arrive | `after` beyond the cursor: GAP. Nothing applied, nothing guessed; the reply below (and optionally a pull) closes it. |
| A **pull and a push** for the same range meet | Whichever commits first moves the cursor; the other is STALE. |
| Agora was **restored from a backup** | A changed `epoch` (announced by `resync_feed --new-epoch`) or a head behind the cursor: RESET, then refill. |
| A **replayed old push** has a head behind the cursor | STALE is decided *before* the head check, so it can never trigger a reset. |

The page's `head` is Agora's newest position at the time the page was built. After applying, `head > cursor` means more changes exist; the next push (or a pull) brings them.

## 4. The reply

Always answer a verified push, whatever `apply` did, with HTTP 200 and the cursor **after** processing:

```json
{"cursor": 129}
```

Agora's next push starts at exactly this position, so the reply is also how a gap is repaired:

| Outcome | Reply cursor | What follows |
| --- | --- | --- |
| applied | `page.next_cursor` | Agora sends what is newer, or a heartbeat when idle. |
| STALE | the consumer's (higher) cursor | Agora's position moves forward to it. |
| GAP | the consumer's (lower) cursor | Agora **sends again from there**: the stream back-fills the gap on its own, one page per push. The consumer may also pull at once (below); both are safe. |
| RESET | `0` | Agora sends from the beginning, one page per push; or the consumer pulls. |

Any non-200, a body that is not `{"cursor": <integer>}`, a redirect (never followed), a timeout, or a connection failure is a **failed delivery**: Agora retries from the same position. A 200 whose cursor is short of the page Agora sent is counted as a failure too (backoff), because the consumer did not take it.

## 5. Delivery guarantees (what Agora does)

- **In order, one in flight per consumer.** Nothing newer is sent until the last reply is in. Positions are assigned in commit order, so a cursor can never skip a change that committed late (see [sync-feed.md](sync-feed.md)).
- **As it commits.** The feed trigger rings a Postgres `NOTIFY` that Postgres delivers at the commit of the identity write, and the worker wakes on it. Typical latency from commit to the POST is well under a second; a floor of `PUSH_MIN_INTERVAL_SECONDS` (0.5 s) between two sends to one consumer coalesces a burst into one push. A lost `NOTIFY` costs at most five seconds (the worker's idle timer).
- **At least once, never a staler page.** A page the consumer did not take is **rebuilt** from the reported cursor on the next attempt, so a retry carries the current state of every entity, not what it was when first sent. A push is never queued as bytes.
- **Retry with backoff**: 1 s, doubling, capped at `PUSH_BACKOFF_MAX_SECONDS` (60 s), until it answers. There is no giving up and no dead letter: the position simply does not move, and everything since is delivered when the consumer is back. A consumer that was down for a week is caught up by pushes, one page (100 changes) at a time.
- **Heartbeat.** When nothing changed, Agora still sends an **empty page** every `PUSH_HEARTBEAT_SECONDS` (60 s): `after == next_cursor == head`, no rows. It proves the stream and Agora are alive, tells the consumer `head` (so a consumer behind it sees it), and makes the consumer's silence meaningful.
- **A new subscription** starts with a heartbeat at the current head, not a replay of history: the consumer does its initial sync by **pull** and its cursor then meets the stream. (A consumer that skips the pull is back-filled by pushes anyway, via the GAP reply.)
- **Isolation.** Each subscription is its own stream. A slow or failing consumer delays nobody else; a send has a `PUSH_TIMEOUT_SECONDS` (10 s) limit.
- **What is in the page** is exactly what the feed would carry for that sync client: its audience's roles, `password_hash` only with `sync:credentials` and only for active, entitled users, never an `agora.*` role, never the break-glass account.

## 6. Detecting a gap and reconciling by pull

A consumer knows it is out of step from any of:

1. **A GAP**: a push whose `after` is beyond its cursor.
2. **Head ahead of cursor**: a heartbeat or a push whose `head` is above the cursor the consumer ends with, and stays above it (a short lag while a back-fill runs is normal; one that persists for longer than a few heartbeats is not).
3. **Silence**: no verified push for **three heartbeat intervals** (`3 × heartbeat_seconds`, learned from the last push, 180 s by default). Agora is down, the path is cut, or the subscription is off.
4. **A RESET** (epoch changed, head behind cursor).
5. **Startup**, and a **safety reconcile** every 15 minutes (the owner may tune it): one pull from the cursor, a check that nothing moves. It exists to catch a consumer-local fault (a receiver that answers 200 but fails to apply); it is not how changes are learned.

Each is answered the same way: **pull from the cursor** per the loop in [sync-feed.md](sync-feed.md) until `has_more` is false (a reset pulls from zero). A pull is just pages applied by the same rule, so a push arriving in the middle is harmless.

A pull **or a back-channel sign-in call** that cannot reach Agora (refused, timeout, DNS, 5xx; [consumer-contract.md](consumer-contract.md) section 6) is an **outage**, not a fault in the consumer: keep serving the cache and keep trying; the next push or successful pull ends it.

## 7. Revocation: what a pushed user row obliges

The revocation guarantee is: **a change made in Agora takes effect in the consumer on that user's next request, within seconds while the consumer is connected, not at the next token expiry.**

On applying a user row, the consumer must act on **every session of that `sub`**, whether it began with a back-channel validation by Agora or with a silent cached login:

| The row says | The consumer |
| --- | --- |
| `is_active: false`, or `grants` has no role of this app (`{}`) | **Ends every session of that user now**, and refuses cached login. |
| `grants` differ from before | The very next request is authorized against the new grants. Authorization reads `grants` **from the cache**, not from the claims captured at sign-in (a session identifies a `sub` and nothing else; the claims read at sign-in served that sign-in only). |
| `password_hash` changed | The next cached login checks the new hash only. |

The feed is the single source of authorization once a session exists; the `grants` returned at sign-in (`/userinfo/`) serve that first request and a cache that has never synced. An app holds no token for an established session (the back-channel token is revoked once the identity is read, [consumer-contract.md](consumer-contract.md) section 3), so there is no refresh to fail: **when the push path is down the backstop is the reconcile pull** (below) and the app's own session lifetime.

| Situation | Time from the change to the user losing access in the consumer |
| --- | --- |
| Consumer connected (the normal case) | Seconds: commit, `NOTIFY`, push, apply; the next request. |
| Push path broken, Agora up | Up to three heartbeat intervals to notice the silence, then one pull (and at worst the 15-minute safety reconcile); the app's session lifetime is the outer bound. |
| Agora down (outage) | Not deliverable: the consumer cannot hear the change. This is the inherent window ([sync-feed.md](sync-feed.md), Limits), bounded by what had synced before the outage. |

## 8. Freshness of cached login (owner ruling, Dec 8, 2026)

Cached login (ruling 5a) refuses when the cache has gone too long without being confirmed current. The rule:

- **The limit** is `policy.cached_login_max_age_seconds`, carried in **every** page (pushed or pulled). It is provisioned on Agora, once per deployment: `CACHED_LOGIN_MAX_AGE_SECONDS`, **default 28800 (8 hours)**, set in the Blueprint's shared env group. The consumer uses the value from the last page it applied; it should not hardcode one, and may expose a local override (default: none) only if the owner asks for per-app divergence.
- **What is counted** is **reachable-but-unsynced** time only. The consumer keeps two timestamps: `last_contact_at`, the last moment it was confirmed current (a verified push that left it in step with `head`, a heartbeat while in step, or a pull that ended with `has_more` false); and `outage_since`, set when a reconciliation pull **or a back-channel sign-in call** fails as an outage (above) and cleared by the next contact.

  ```
  age = (outage_since or now) - last_contact_at
  cached login (and every request of a cache-mode session) is refused when age > limit, or when there has never been a contact
  ```
- **The clock is suspended while Agora is unreachable**: `age` stops growing at `outage_since`, so an outage of any length never locks anyone out: **the cache does not expire during an outage** (owner ruling, Dec 9, 2026; the silent cache sign-in it serves is [consumer-contract.md](consumer-contract.md) section 6, with MFA off in outage mode).
- **When Agora is restored**, the first contact (the next push, or the pull the consumer runs on noticing) sets `last_contact_at` and clears `outage_since`: sync resumes, and freshness evaluation resumes **from the restored contact** (age 0). The consumer's catch-up is the ordinary stream or pull.
- Reachable but unsynced is exactly the case the limit exists for: Agora answers but the cache is not being brought current (a rotated sync secret, a broken receiver, a subscription dropped). The age then grows until the cache is refused.
- Reading: the limit applies to **new cached logins and to existing cache-mode sessions alike** (those re-read the cache on every request, and a stale cache is stale for both). The owner's ruling speaks of "cached-login freshness"; this is the consistent reading and is flagged on the issue for confirmation.

## 9. Security of the push

- **Authenticity** is the signature. The receiver has no other authentication, so it must verify before it does anything else, and reject on any failure. It is reachable by anyone who can reach the URL: keep the body cap, do no work before verification beyond reading the body, and rate-limit by source if the platform allows.
- **No shared secret** exists to provision or leak: the receiver needs only the public JWKS, which it fetches to verify the signature.
- **Replay**: a captured push can be replayed to the receiver for `exp` (five minutes). The apply rule makes a replayed page STALE (ignored) unless the consumer has not moved since, in which case the page is the genuine next change applied a little early. One residual: a replay of a push from **before** an epoch change, within five minutes of it, makes a consumer reset and refill. That costs one pull, and cannot grant or keep access.
- **Transport**: https only, certificate verified, redirects not followed by Agora. The push URL is on `.jstem.io` by construction.
- **Credential data in the body.** A push to a consumer with `sync:credentials` carries `password_hash` (PBKDF2-SHA256) for users entitled to that app, exactly as the feed does, over TLS to a URL the owner declared. If that is not acceptable for a deployment, drop `sync:credentials` from the sync client (no hashes anywhere, no cached login).
- **Logging**: Agora logs failures with a status or exception class and never a body. The consumer must not log bodies either.

## 10. Operating (Agora's side)

- **The worker** is `manage.py push_changes`, a Render background worker (`agora-push` in the Blueprint; [deploy.md](deploy.md)). `manage.py push_changes --once` makes a single pass. It holds the signing key and nothing else sensitive, and is safe to run twice (rows are locked with SKIP LOCKED); SIGTERM stops it between deliveries.
- **`manage.py push_status`** shows, per subscription: enabled, the consumer's reported cursor against the head and how far behind, the last successful delivery, consecutive failures and the last error. A consumer that keeps failing shows here first.
- Settings (environment; defaults in `config/settings.py`):

  | Setting | Default | |
  | --- | --- | --- |
  | `CACHED_LOGIN_MAX_AGE_SECONDS` | 28800 | the cached-login limit, in every page |
  | `PUSH_HEARTBEAT_SECONDS` | 60 | idle heartbeat; consumers treat 3x as silence |
  | `PUSH_MIN_INTERVAL_SECONDS` | 0.5 | floor between sends to one consumer |
  | `PUSH_BACKOFF_MAX_SECONDS` | 60 | longest wait between retries to a failing consumer |
  | `PUSH_TIMEOUT_SECONDS` | 10 | connect and read |
  | `PUSH_PAGE_LIMIT` | 100 | changes per push |
  | `PUSH_JWT_SECONDS` | 300 | a push's lifetime |

- **After restoring the database from a backup**: `manage.py resync_feed --new-epoch` (as before). The subscriptions' state is part of the database and rewinds with it; a consumer ahead of the restored head is told by a page whose `head` is below its cursor, and resets.
- **Signing key rotation**: pushes are signed with the current key; the JWKS publishes the current and the inactive key, so a consumer that refetches on an unknown `kid` verifies across a rotation.

## 11. Checking a receiver against this page

A consumer PR is conformant when each of these is true, and says where:

1. Verifies the JWS as in section 2: RS256 only, `typ`, `iss`, `aud` = its sync client id, `exp` **required and checked**, JWKS refetch on an unknown `kid`; a failing push is `400` and changes nothing.
2. Has one `apply(page)` used by both the receiver and the pull loop, with the rule of section 3, in one transaction with the cursor row locked (all five outcomes: applied, stale, gap, reset, and the epoch check first).
3. Replies `200 {"cursor": <its cursor after processing>}` to every verified push.
4. Ends all sessions of a user whose row is inactive or has no role of the app, and authorizes from the cache's `grants` (section 7); checked by a test that applies a deactivation push and then makes a request with an established session.
5. Tracks `last_contact_at` and `outage_since`, uses `policy.cached_login_max_age_seconds`, and refuses cached login and cache-mode requests by the formula of section 8; a test shows an outage of days does not refuse and 8 h of reachable-but-unsynced time does.
6. Runs a reconcile pull on the five triggers of section 6, including silence of `3 × heartbeat_seconds`, and treats an unreachable Agora as an outage, not an error.
7. The receiver endpoint is POST-only, body-capped, writes only through the sync process's writer role (the web process stays `SELECT`-only on the cache), and logs no bodies.
8. The path it mounts is the one in the clients file.

## 12. Where this is executed

`apps/oidc/tests/test_push.py` runs the stream against `ReferenceCache` (`apps/oidc/tests/support.py`), the reference consumer: delivery of grants, deactivations and password changes with no pull; the heartbeat; pacing; the page equal to the feed page; lost, duplicated, overtaken, gapped and forged pushes; the expired-push trap; backoff and catch-up after an outage; epoch and restore resets; the freshness clock; the NOTIFY wake-up; the declaration rules. `tools/check_consumer_contract.py` checks the feed fields the push relies on (`after`, `policy`) from the consumer's own side. The JSON example above is checked against the live push by `apps/oidc/tests/test_docs.py`.
