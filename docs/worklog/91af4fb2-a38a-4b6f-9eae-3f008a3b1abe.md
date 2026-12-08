# Kernel K1: identity, org-tree RBAC, locations

Session: 91af4fb2-a38a-4b6f-9eae-3f008a3b1abe

Built the skinny standalone kernel on `feat/kernel-k1`, off `main`. Authority: the committee report as approved and amended by the owner's Dec 7 rulings (jstem-devops #53); where they differ, the rulings win. The S0 spike (PR #5, `spikes/kernel_s0/`, with its spike report) was read as reference; its findings are implemented as fixes below, and none of its shortcuts were copied (its single-file harness, its settings-dict client registry, its unguarded feed writes). The PR is opened against #53's kernel sequence and **not merged**.

## What landed

Nine local apps, all literal in `INSTALLED_APPS`; no Django admin; custom user model (`accounts.User`) from the first migration.

- **tenancy**: tenants and the org tree (corporate root, site children). Two levels, same tenant, never moves tenant: enforced by a database trigger as well as by the service.
- **accounts**: user (UUID `sub`, case-insensitive unique email), membership (a user can belong to several tenants), local sign-in with step-up (`?reauth=1`), password set/reset by signed link, PBKDF2 as the only hasher. Deactivate, never delete: `DELETE` on users, memberships, tenants, nodes and locations is refused by a trigger.
- **access**: the central role catalog (`catalog.toml`, a repo file, with a loader that checks delegation closure, platform roles never tenant-grantable, identity-class roles carry only identity permissions), the resolver (inheritance expanded downward, no deny rules, respects active node/tenant/membership), and **the single policy path** (`apps.access.services`): grants and revokes, invites, member removal, user deactivation, tenant and structure changes, each with an append-only `AuditEntry` in the same transaction. Ceilings are the union of `can_grant` of roles held; authorization is checked before structure so refusals leak nothing; self-change is always refused; last-owner and last-platform-admin guards. Platform authority is a platform tenant holding ordinary grants; no admin boolean exists (an architecture test fails if one appears).
- **locations**: one `Location` model with kinds `production_site`, `facility`, `customer_site`. A production site is a type and nothing more. Operating sites get a 1:1 org node in the same transaction; customer sites have no node. Archived, never deleted; contacts and external refs are JSON. No gateway/workflow/constraint machinery.
- **oidc**: django-oauth-toolkit 3.4.2 as the issuer; issuer from `AGORA_ISSUER` (validated at startup: https on `.jstem.io`, or localhost in DEBUG). One `ClaimsBuilder` serves the ID token, userinfo and the feed. Clients are declared in a TOML file and applied by `sync_oidc_clients`. The ruling-5 sync feed: `GET /sync/v1/feed`, client-credentials, scopes `sync:read` and `sync:credentials`, cursor/epoch/head, DB triggers behind it.
- **breakglass**: one CLI-provisioned account in its own table (not a User), unadvertised configured path, single use (rotation required before the next sign-in), every use logged append-only and alerted, narrow scope (triage, rotate a client secret, set redirect URIs).
- **outbox**: transactional email only through the outbox; `send_outbox` drains with SKIP LOCKED, backoff, bounded attempts, body scrub after send. Only this app imports Django's mail module.
- **console**: the one HTMX UI at platform and tenant scope. Out-of-scope controls are absent from the page, never disabled; unknown or invisible tenants are a uniform 404.
- **core (shell)**: favicon wired, suite icon bar on signed-in surfaces only (same registry and env names as Moab), `/.well-known/stemcell-suite.json`, login throttle, 403/404 pages.

No licensing or entitlement machinery exists anywhere (owner ruling); an architecture test checks model and catalog vocabulary.

## S0 findings, as fixed

| S0 finding | K1 |
| --- | --- |
| DOT does not check `is_active` on refresh | refresh refused for inactive users in the validator, and deactivation revokes tokens and grants in the same transaction |
| `prompt=none` returns 500 | `AuthorizeView` answers `login_required` for anonymous users, succeeds silently for signed-in ones; tested |
| custom claims silently dropped | `grants` mapped to the `openid` scope in the validator; tested through a real code exchange |
| PKCE `plain` accepted | S256 only; every RFC 9700 gate on (also hashes tokens at rest) |
| mounting `oauth2_provider.urls` exposes a management UI | only protocol endpoints are mounted at the root; a test asserts the UI paths 404 |
| feed honesty: writes that bypass services are invisible | triggers on user (identity columns only), membership, grant, tenant, node; fan-out for tenant/node changes |
| feed order must equal commit order | `pg_advisory_xact_lock` before the insert, so positions follow commit order |
| two issuer URLs for the RP | documented ([oidc-clients.md](../oidc-clients.md)) |
| signing key is one global setting | `OIDC_RSA_PRIVATE_KEY` (env or `_FILE`) plus an inactive key for overlap rotation; `check --deploy` demands the key |
| outage-time login is a brute-force target | login throttle (hashed email and IP) in core, documented as a requirement for the client side |

## Decisions worth a reviewer's eye

- **Feed epoch and restore.** `head < cursor` alone cannot catch a cache that was *behind* the restored head and holds users the restored database never had. So restores get an explicit `resync_feed --new-epoch` (documented in deploy.md and sync-feed.md); the automatic rule is only the backstop.
- **Deploy hook never prints a secret.** `sync_oidc_clients --vault-only` refuses to generate a client secret (it must come from `OIDC_CLIENT_SECRET_<ID>`), because pre-deploy logs are retained. Local use still generates and shows once.
- **Admin does not imply use.** Tenant owner/admin carry identity permissions only, so an owner cannot reach location management or module roles until granted (a single-owner tenant therefore needs platform or a co-owner to grant it use roles). Intentional; flagged because it surprises people.
- **Layers and isolation as contracts.** `.importlinter` adds a layers contract (console > breakglass > oidc > locations > access > accounts > tenancy), a break-glass isolation contract (direct imports only: it reaches OIDC config through `oidc.services`), and a contract that only tests import `config.testkit`. The only carve-out from the seam rule is test code. I checked the layers contract fails on a deliberate upward import.
- **Break-glass on Render is by CLI from the shell**, never an environment default; the blueprint test fails if a break-glass password variable name appears in `render.yaml`.
- **Mail credentials live on the cron service only**; the web service enqueues.

## Known limitations (documented, not hidden)

- The **favicon is a derived placeholder**: the junglestem brand set's temple-mark exports are not in the repo or on this machine. `favicon-32.png` and `apple-touch-icon.png` were derived from Moab's `suite-agora.png` temple mark on the dark ground; `apps/core/static/core/img/README.md` says so and what to replace.
- The **moab.\* and canopy.\* roles are S0's placeholders** until the cutover work confirms real ones.
- **Sync-lag window**: revocation in an outage equals the sync interval; credential hashes live in client caches (read-only role, entitled-and-active filter, separate scope).
- `auth_time` is DOT's `last_login`, inexact across devices.
- Invite responses are uniform, but an existing user's global name is still visible to a tenant that invites them; site-scoped admins see all of their tenant's members.
- Deferred: locations machine API/DRF (K2/S5), token introspection, TOTP, deny rules, feed-log pruning.
- Test runtime is a few minutes: PBKDF2 at Django's iteration count dominates.

## Verification (local, in the worktree)

Python 3.12, local Postgres. `manage.py check` clean; `check --deploy` with a generated key clean apart from Render-terminated TLS notes; `makemigrations --check` no changes; full suite 269 tests OK; `lint-imports` 5 contracts kept (and the layers contract proven to fail on a deliberate violation); `config.test_arch12_registration` and `config.test_kernel_arch` OK; `tools/ci/pip_audit_gate.py` no known vulnerabilities (DOT's dependencies included); `tools/render/validate_blueprint.py` valid; pyflakes clean apart from two intentional re-export/registration imports. The suite was also run with `DJANGO_DEBUG=0` and the CI issuer, to match CI, not the developer's DEBUG environment.

Not run locally: gitleaks and semgrep (no binary or Docker here); they run in CI. GitHub CI jobs target the self-hosted `herd` runners and may queue if none are online.

## For the cutover work

[docs/sync-feed.md](../sync-feed.md) is the cache-side contract (schema, auth, pull loop and reset rule, cache tables, cached-login algorithm, limits); its JSON example is checked against the live feed by `apps/oidc/tests/test_docs.py`, and `ReferenceCache` in `apps/oidc/tests/support.py` is a working consumer.

## Follow-up: PR #6 `sec-semgrep` failure

Session: 91af4fb2-a38a-4b6f-9eae-3f008a3b1abe

`sec-semgrep` failed on the first CI run of PR #6 with one blocking finding, `python.django.security.nan-injection` at `apps/accounts/views.py:23`: `reauth = bool(request.GET.get("reauth"))` typecasts user input. The other four required checks were not affected.

**Root cause, not suppression.** The finding was fair about the code even if not exploitable: `bool("0")` and `bool("false")` are `True`, so any non-empty `?reauth=` value, including `0`, forced a signed-in user back through the login form. The only producer is the issuer's `AuthorizeView`, which always sends exactly `reauth=1`, so the fix is an exact match: `reauth = request.GET.get("reauth") == "1"`. No `nosemgrep` comment was added.

**Test.** `ReauthParameterTests` in `apps/accounts/tests/test_accounts.py`: `?reauth=1` shows "Confirm it is you" to a signed-in user; `0`, `false`, `nan`, empty and `yes` do not (the user is redirected as already signed in). The existing step-up tests in `apps/oidc/tests/test_issuer.py` still pass.

**Verification.** I ran the exact CI command locally with the pinned version (`semgrep==1.187.0` via `uv`, since Docker is not permitted on this machine): same 168 tracked files and 55 rules, 0 findings (it reported 1 on the CI run). Accounts and issuer tests pass. The earlier whole-suite run and `lint-imports` were unaffected by this one-line change; CI re-runs all five checks on the pushed commit.

Local note: the bundled Postgres under `.localdb` had stopped between sessions; `tools/localdb.py` restarts it (a stale `postmaster.pid` had to be removed first).
