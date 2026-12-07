# Agora kernel tier: planning proposal (Claude seat)

Session: 09997962-5286-4459-b904-371bfe528497
Status: **proposal for the planning committee. Not a decision.** Planning only; no implementation code. Written Dec 7, 2026.

Sources read: jstem-devops #53 (body and every ruling comment), #25, #52, #51; this repo's README, `docs/index.md`, AGENTS.md, scaffold settings, `.importlinter`, the ARCH-12 registration test and `render.yaml` stub; stemcell-moab's `apps/access` (the identity model Moab will migrate off); the original Canopy's `tenants`, `accounts`, `notifications` models and its archived RBAC guide (read-only evidence, per the "two Canopys" ruling).

How to read this: **Rulings** (from the design record) are treated as binding and quoted as such. **Recommendations** are mine and say so. Where a ruling is ambiguous or two rulings pull against each other, section 3 flags it with my default, so nothing is decided silently.

---

## 1. Summary and recommendations at a glance

The kernel is six small Django apps on the existing `apps.core` shell, built as one deployable that is identity-first and stays independent of everything above it. It ships in four releases, each usable on its own: **K1** (identity, org-tree RBAC, delegated administration, OIDC SSO, the skinny standalone), **K2** (CRM locations), **K3** (notification substrate), **K4** (hardening for a second customer).

| Decision | Recommendation | Section |
| --- | --- | --- |
| OIDC provider library | `django-oauth-toolkit` (DOT), confirmed or rejected by a one-week S0 spike against a fixed checklist. Fallback: Authlib. Never hand-rolled. | 5.4 |
| Tenancy | Multi-tenant data model from day one (`tenant_id` everywhere); a single-tenant deployment is just tenant count 1. Deployment topology stays open. | 3 (A1) |
| Access model | A grant is `(user, org node, role)`, and every role belongs to exactly one module. Effective access at a node = union of grants on the node and its ancestors. No deny rules. | 5.2 |
| Org node vs CRM location | Two tables, linked 1:1 for every operating site. The org node is the RBAC and notification scope; the location is the place in the world. | 3 (A2), 5.5 |
| Delegation | One policy function, data-driven from the role catalog (`can_grant`), with catalog invariants enforced in CI. | 5.3 |
| Role catalog source | Files in the repo, synced at deploy; read-only in the UI. Role and module keys are a contract with app code. | 5.2 |
| What the token carries | Resolved per-node grants, filtered to the audience app, short-lived, refreshed server-side. Apps never see the tree. | 5.4 |
| Notification substrate | A subscription registry plus a recipient resolver, **not** a delivery engine. Alert delivery stays with Canopy/Grafana (#52). Agora sends only its own transactional email. | 5.6 |
| Packaging | One repo, one codebase. The kernel edition is its own settings module with a literal `INSTALLED_APPS`; product apps never import into it (import-linter). Needs a deliberate amendment to the ARCH-12 test when the first product app lands (not before). | 7 |
| Machine API | No API before K2. DRF arrives with the K2 locations API, because Canopy is then the named consumer; plain JSON views are the minimum-footprint alternative. | 5.5 |
| Co-hosting the kernel inside the product instance | Defer. Product Agora is an OIDC client of a kernel instance, like Moab and Canopy. | 7 |
| Django admin | Not installed. One UI with two authority levels (platform, tenant) instead. | 5.3 |

Top three things I need from the committee or Charlie before S1 starts: **A1** (is the IdP one shared instance for all tenants, or one kernel per client?), **A2** (what does "client site" mean, and is a customer's ship-to address an org node?), **A6** (the exact delegation tiers). Everything else has a safe default.

---

## 2. Binding rulings, and what the original Canopy tells us

### 2.1 Rulings this plan is built on

- **Build sequence** (#53, "Product named"): kernel/skinny tier first; then formulation and production on ZEN + SpiffWorkflow (gated on the #52 spike); then in-app order entry and the outbound invoicing seam; inventory via RFID last.
- **Identity** (#53): users are centralized; the **Django stack** is the IdP (no bundled third-party IdP); suite apps are OIDC clients; roles defined centrally, enforced per app from token claims; identity may run as its own small hosted instance; the skinny app carries enough UI for CRM and per-site RBAC.
- **Org tree** (#53): at least one corporate parent with multiple site children, each with its own management and users. Access = user × org node × application module. Corporate access is **implied downward at the same level**. Notification subscriptions are **opt-in per site and do not inherit**; they resolve by location + role.
- **Tenant-owner delegation** (#53): two administration layers. Platform (jungleSTEM) decides what tenants, sites, roles and modules **exist**. Tenant owners assign their own users within their own subtree. Hard tenant boundary; assign from the central catalog only; no self-escalation; same inheritance semantics; every assignment logged with who made it. The tenant-assignment UI is part of the core from the start.
- **CRM** (#53): not sales-facing. Holds client site info for shipping and gateway binding; drives orders to external invoicing. **One location model**; a production site is a constrained type. Agora is system of record for locations; Canopy consumes them. Every fact has exactly one home.
- **Architecture** (task brief, AGENTS.md): modular monolith, HTMX-first, cross-app calls only through `apps.<app>.services`, app presence is `INSTALLED_APPS` membership, DRF only per named consumer, UTC stored, viewer-local displayed. Every dependency needs a reason.
- **Engines** (#52): not integrated; plan the boundary only. Notifications and alerts ship through Canopy/Grafana, not a notifier of our own.

### 2.2 The original Canopy as evidence (not as a guide)

Read from the frozen `junglestem/canopy` repo. Where it differs from current doctrine, doctrine wins.

| Original Canopy | What it shows | Carry forward? |
| --- | --- | --- |
| `Clients(is_tenant)`: a tenant and its customers are rows in one table; `Locations` belong to a client. Scopes are `tenant`, `client`, `location`. | "Client" there means the tenant's **customer company**, and gateways sit at customer sites (VMI). This is the likeliest meaning of "client site info for shipping and gateway binding" in #53. It also means the tree there had **three** tiers, not two. | The evidence behind ambiguities A2 and A3. Not copied: tenant and customer do not share a table here. |
| `UserRoleBindings(user, role, scope_type, scope_id)` with three global roles and a role→permission map. | A grant is user × role × scope, which is the shape ruled here. | Yes, with `module` added and the scope being an org node. |
| `users.is_corporate` flag decides whether a binding fans out to children. | Inheritance as a **user attribute** is a footgun: it applies to all of a user's bindings at once. | No. Inheritance is a fixed property of the tree here. |
| A hard-coded exception ("tenant manager may `inventory:view` clients under it"). | Exceptions grow inside policy code when the model cannot express them. | No. Express it as a role and a module, or do not allow it. |
| One role per `UserProfile`; roles table `managed=False`. | A single role per user does not fit user × node × module. | No. |
| `notifications` app: business hours, holiday rules, cooldowns, email-pending state, per-user preference toggles. | A full alerting engine inside the app. #52 and #51 rule this out: alerts ship through Canopy/Grafana. Preferences were per user and per type, not per site. | No. Only the opt-in registry and the resolver are carried (and made per site). |
| Archived `rbac_old.md` marks the RBAC design as superseded. | The old design had no tenant-admin delegation and no audit. | n/a |

---

## 3. Ruling ambiguities and tensions (needs a call)

Each row has my default, so work can start. **Bold** rows block S1 or S2 if the default is wrong.

| # | Ambiguity | Why it matters | Default / recommendation |
| --- | --- | --- | --- |
| **A1** | **Topology.** #53 says identity "may run as its own small hosted instance for the suite" and the delegation ruling says "hard tenant boundary… no visibility into another tenant", which implies many tenants in one IdP. The `render.yaml` stub says "one deployment per client instance is the working assumption". Both cannot be the default. | Decides whether platform staff live in every instance, whether `tenant_id` is mandatory, and what the Render blueprint is. | Build the **multi-tenant data model** now (a `tenant_id` on every tenant-owned row, enforced by the services layer and tests). A per-client kernel is then the degenerate case (platform tenant + one customer tenant). Leave the topology open; revisit before the second customer. The stub's assumption is not binding. |
| **A2** | **Org node vs CRM location.** Are they the same row? "Notifications resolve by location + role" and "locations are data" read as if they are. But the original Canopy shows CRM locations also include **customer** sites, and nobody wants 5,000 ship-to addresses in the RBAC tree (a corporate grant would expand over all of them). | Shapes the data model, claims size, and what Canopy binds to. | **Two tables, 1:1 for operating sites.** `OrgNode` is who works where; `Location` is a place. Creating a site creates both in one transaction. Customer sites are `Location` rows with no org node. Alternative if "client" means only the tenant's own sites: merge them and skip the link. See 5.5. |
| **A3** | **Tree depth.** "At least one parent and multiple children" does not say whether regions between corporate and site, or customer orgs below the tenant (as in the original Canopy), are allowed. | Schema is cheap either way; UI and validation are not. | Schema supports any depth (parent FK + materialized path). A v1 validation rule enforces exactly two levels (`corporate` → `site`); relaxing it needs no migration. |
| **A4** | **"Access level" semantics.** "Same level at all child sites" suggests ordered levels. Manufacturing has non-linear roles (a QC approver is not "above" an operator). | Linear levels make claims and checks trivial but cannot express sign-off separation. | A role is a **named role within a module**; no global ranking. "Same level" means "the same role". Escalation is governed by an explicit `can_grant` list, not rank. |
| A5 | **No deny rules.** Corporate access is implied down; can a site carve a corporate user out? | A carve-out is the first request every multi-site customer makes. | No deny rules in v1. Flag as a likely future ask; it would be a second assignment type ("block"), not a change to inheritance. |
| **A6** | **Delegation tiers.** The ruling gives levels ("a level above the admin authority they themselves hold") but not the ladder. Unspecified: whether a site-scoped admin exists; whether equal-level grants are allowed; whether an owner may grant themselves operational roles; who may revoke an owner. | This is the security core of the kernel. | `tenant_owner` (always at the corporate node) and `tenant_admin` (assignable at the corporate node or at one site). Owner may grant owner and admin; admin grants module roles only. Nobody may grant themselves an **identity-class** role. Self-grant of ordinary module roles is allowed. Last owner cannot be removed. Detail in 5.3. |
| A7 | **Notification scope.** #53 calls it a "substrate shared by Canopy and Moab"; #52 and `docs/index.md` say alerts ship through Canopy/Grafana, "not a notifier of our own". And "subscriptions resolve by location + role" admits two readings: (a) a user opts into a topic at a site; (b) a channel (an email list, a Grafana contact point) is bound to site + role. | Decides whether we build a delivery engine. | Registry + resolver, no delivery engine; Canopy generates Grafana contact points from the resolver's output (#51 decision 3). Reading (a) in K3, with the channel as a second **target type** on the same table later. Agora sends only its own transactional email (invites, resets). |
| A8 | **Where jungleSTEM staff live, and "support".** #53 says jungleSTEM can review assignments in support. | Needs a way into a tenant that is not a membership and is always logged. | A reserved **platform tenant**. Platform roles (`platform_admin`, `platform_support`) are grants in it; cross-tenant action names the tenant explicitly and is audited with both tenants. `platform_support` is read-only. No `is_superuser`-as-authority. |
| A9 | **User ↔ tenant cardinality; email uniqueness.** | Consultants and accountants will want two tenants. A globally unique email lets a tenant admin probe whether an address exists elsewhere. | One user, one tenant in v1 (FK; migratable to a membership table later). Email globally unique. Tenant admins **invite**; the response is identical whether or not the address exists elsewhere, and a collision is resolved out of band by email. |
| A10 | **Entitlements.** The RFID economics in #53 are per client site ($250/mo/site). Modules may be licensed per tenant or per site. Not ruled. | A grant for an unlicensed module should not be possible, and per-site licensing is painful to retrofit. | Add `Entitlement(tenant, module, node NULL)` now: null node means the whole tenant; a node means that subtree. Platform-administered. Grants and claims honor it. If licensing never gets per-site, the column stays null. |
| A11 | **ARCH-12 vs a skinny edition.** `config/test_arch12_registration.py` requires every on-disk app to be in the one `INSTALLED_APPS`. A kernel-only deployment of the same repo breaks that parity. | The rule is CI-enforced and was written deliberately. | No conflict until the first product app exists. Then amend the test to be per-edition (section 7). This is an owner-level rule change: flagging it, not doing it. |
| A12 | **"Zero manual tokens"** (#51 cross-phase requirement) vs OIDC client secrets and a signing key. | An IdP cannot be bootstrapped with nothing secret. | Treat the requirement as binding for the kernel too. Clients are declared in a repo file; the deploy step creates each client's secret and writes it into the app's secret store. The signing key is generated by a deploy-time command. Depends on deploy tooling that does not exist yet (see risk R9). |
| A13 | **"Platform manages the role catalog"** vs files in git. | A catalog edited through a UI can contain roles no app understands. | Catalog is a repo file, synced at deploy, read-only in the UI. Platform administers it through PRs, which satisfies "central" and makes role changes reviewable. Say so if the intent was a runtime UI. |
| A14 | **MFA, federation, logout semantics.** None is ruled. #25 lists cross-app logout as open. | Cheap to design in, painful to retrofit. | Do TOTP for admin-class roles in K4. Refresh-token-bound sessions (5.4) give revocation within minutes without back-channel logout. No external-IdP federation in v1; note that enterprise tenants will ask. |
| A15 | **User deletion and batch records.** Operator sign-offs in the electronic batch record reference a person for years. | Hard deletion destroys the record; erasure requests conflict. | Users are never deleted, only deactivated; `sub` is immutable; product records store `sub` plus a display-name snapshot. Retention policy for erasure is a later legal call. |

Also not ruled, but affecting packaging: the **vocabulary** of "module" (Agora: orders, production, inventory) versus Moab's "domains" (devops, finance, prism, canopy). Plan: a module belongs to one app, keys are namespaced (`moab.finance`, `agora.orders`), and Moab's domains map one-to-one onto Moab modules.

---

## 4. Component breakdown

New local apps under `apps/`, alongside the existing `apps.core`. Cross-app calls go through `services.py` only (already enforced by `lint-imports`). I add one more contract: a **layers** contract over the `services` modules so the call graph is acyclic.

```
oidc            (top: consumes everything below)
notifications   locations
access
accounts
tenancy
core            (shared kernel leaf: layout, theme, time helpers; imports no local app)
```

| App | Owns | Key services (illustrative, no code) | Calls |
| --- | --- | --- | --- |
| `core` (exists) | base layout, theme, HTMX, time helpers, `/healthz`, a generic table/form pattern for the management UI | unchanged | nothing |
| `tenancy` | tenants, org tree, tenant app adoption, entitlements | `create_tenant`, `create_node`, `ancestors`, `subtree`, `tenant_of_node`, `is_entitled` | core |
| `accounts` | the user model, invite/activate, password reset, sessions, login throttle | `invite_user`, `deactivate`, `authenticate`, `user_summary` | tenancy |
| `access` | the role catalog, assignments, **delegation policy**, effective-grants computation, the audit trail | `assign`, `revoke`, `can_administer`, `effective_grants`, `users_with(role, node)`, `rbac_version`, `audit_events` | tenancy, accounts |
| `locations` | CRM locations, kinds (production site constraints), contacts, external refs, the read API for Canopy | `create_site`, `upsert_location`, `get_production_site`, `list_locations` | tenancy, access |
| `notifications` | topic catalog, subscriptions, the resolver, an outbox for Agora's own email | `subscribe`, `unsubscribe`, `resolve(topic, node)`, `emit` | tenancy, accounts, access |
| `oidc` | provider (wrapping DOT), the suite-client registry, claims builder, key management, discovery, `/.well-known/stemcell-suite.json` | `build_claims(user, client)`, `register_clients` | everything below |

Why six apps and not one: the layers match the deployable steps (K1 = tenancy, accounts, access, oidc; K2 adds locations; K3 adds notifications), and each has a distinct test surface. Why not more: I rejected a separate `console`/`ui` app. Each app owns its views; pages that compose several apps (a user's page showing assignments and subscriptions) live in the highest app they need, calling services downward. If that proves awkward, a `console` app is an easy later addition.

**Deliberately not built in the kernel:** SAML or social login; SCIM; Django admin; per-user permission overrides; deny rules; tenant-defined roles or modules; any sales CRM feature (pipeline, deals, leads); a delivery engine for alerts; a workflow engine.

Management UI (HTMX, server-rendered, family theme):

- Platform authority: tenants, org nodes and sites, entitlements, adopted apps, the catalog (read-only view), audit review, suite clients.
- Tenant authority: people, invitations, assignments across my subtree, my sites' locations, subscriptions, my audit log.
- One UI code path with the authority scoped by who is logged in. A platform admin is not a different UI; they act with an explicit tenant context.

---

## 5. Design

### 5.1 Tenancy and the org tree

- `Tenant` is explicit. The platform tenant is a reserved row of kind `platform`.
- `OrgNode`: parent FK (null only for the tenant's single root), `kind` (`corporate` or `site`), a stable `code` unique per tenant, a materialized `path` and `depth` maintained by a service function. Trees are tiny (about a handful of nodes up to roughly 30 sites), so no `ltree` extension and no tree library: footprint over cleverness. Moves are platform-only and rare.
- Only platform authority creates, moves or archives nodes (ruling: platform decides what sites exist). Sites are archived, never deleted, because grants and audit reference them.
- The tenant boundary is enforced in the services layer: every tenant-owned model carries `tenant_id` and a mandatory scoped manager; a contract test walks every model and fails if one is tenant-owned but unscoped. A leak-test matrix (act as tenant A, try every read and write on tenant B) is part of CI from S1. **Recommendation:** app-layer scoping in v1; evaluate Postgres row-level security in K4 (it complicates migrations and connection handling, so it is a hardening step, not a foundation).

### 5.2 Access model

A grant (assignment) is `(user, node, role)`. A role belongs to one module, so "user × node × module" is the shape of the data and the role says what level in that module.

- **Effective access** at node N for module M = the set of roles from grants on N **and on every ancestor of N**. This is the "corporate implied downward at the same level" ruling, and it is the whole inheritance rule. A grant at a site never flows up or sideways.
- Roles are named, not ranked (A4). Apps map role keys to capabilities in their own code; the catalog documents the intent. Alternative considered: central permission strings in the catalog (the original Canopy had `orders:view`, `orders:modify`). I rejected it for v1 because a permission layer is a second contract to keep in sync across three apps. It can be added later without a change to the grant model.
- **Catalog**: a repo file listing apps → modules → roles (`key`, label, description, `tenant_grantable`, `can_grant`, `grants_modules`), and notification topics. `manage.py sync_catalog` is idempotent and runs in the pre-deploy step. Keys are append-only (retire, never rename). Role and module keys are a contract with app code, which is why the catalog is not editable at runtime (A13).
- **Entitlements** gate everything: no grant in a module the node is not entitled to, and claims are filtered by entitlement.
- **rbac_version**: a per-tenant counter bumped on any grant, revocation, tree change or entitlement change. It goes into the token so apps and tests can see staleness.

Illustrative catalog fragment (data, not code):

```
identity: platform_admin  platform_support  tenant_owner  tenant_admin
agora.orders:      viewer  clerk  manager
agora.production:  operator  qc  manager
agora.locations:   viewer  manager        # the CRM module
moab.finance:      reader
```

### 5.3 Delegated administration (no self-escalation)

All administration, platform and tenant alike, goes through one function: `access.services.can_administer(actor, change)`, called by `assign` and `revoke`, which are the **only** write paths. The audit row is written in the same database transaction as the change. A change is allowed only when all of these hold:

1. **Tenant boundary.** Actor's authority tenant = node's tenant = target user's tenant. Platform actors name the tenant explicitly, and the event records both tenants.
2. **Scope containment.** The actor holds an identity-class role G on a node that is the target node or one of its ancestors (same inheritance as everything else). A `tenant_admin` granted at one site can administer only that site.
3. **Catalog authority.** The role being granted is `tenant_grantable` and is listed in G's `can_grant` (for identity-class roles) or in a module listed in G's `grants_modules` (for module roles). Platform roles are never `tenant_grantable`.
4. **Entitlement.** The module is entitled at the target node.
5. **No identity-class self-grant.** An actor cannot grant themselves an identity-class role, and cannot change or revoke their own identity-class grants.
6. **Cannot touch what you cannot grant.** Revoking or modifying an existing grant requires the same authority that granting it would. A `tenant_admin` cannot demote an owner.
7. **Last owner.** The last `tenant_owner` of a tenant cannot be removed except by platform authority.

Authority is monotone **by construction**, and the invariants are CI tests over the catalog file, so a catalog PR that breaks them cannot merge: for every role R in G's `can_grant`, `can_grant(R)` is a subset of `can_grant(G)` and `grants_modules(R)` is a subset of `grants_modules(G)`; no platform-class role appears in any tenant role's `can_grant`; no tenant-grantable role carries platform rights. A property-based test generates random catalogs, actors and changes and checks that no sequence of allowed changes yields a grant outside the ceiling.

**Audit.** `AuditEvent` is append-only: a Postgres trigger raises on UPDATE and DELETE (a few lines of SQL in a migration, no dependency). Each row records the actor and the actor's authority tenant, the action, the subject user, node, role, a before/after snapshot, a request id and the UTC time. The tenant can read its own log (its management record); `platform_support` can read any tenant's log. Events also cover tree changes, entitlement changes and logins to the management UI.

**Why no Django admin.** It is a second write path that bypasses `assign`, the policy function and the audit row. Dropping it costs a thin platform console, which is the same code as the tenant UI at a wider scope. I recommend not installing it. Alternative: install it for platform staff only, with all model writes routed through the services, which gives most of the ceremony back for little saving.

### 5.4 Identity and OIDC

**Library (recommendation, to be confirmed by spike S0).** `django-oauth-toolkit` (DOT): maintained, widely used, OIDC provider built in, authorization-code flow with PKCE, rotating refresh tokens, client credentials, discovery and JWKS, RP-initiated logout, custom claims through a hook. It moved out of Jazzband into the `django-oauth` org; I found no sunset notice, but its README asks for maintenance help, so the maintenance-health risk (R1) is real. Runner-up: Authlib's Django OIDC server components (more assembly, one maintainer). Rejected: hand-rolling the protocol; `django-oidc-provider` (stale). The spike is a fixed checklist: PKCE S256 enforced; custom claims in ID and access tokens (are access tokens JWT? if not, how do API consumers get claims); refresh rotation and reuse detection; `max_age`, `prompt` and `auth_time` support; key rotation with overlap in JWKS; `backchannel_logout` (expected missing); how it behaves under multiple clients and tenants; the OpenID Foundation conformance suite for the Basic OP profile, or a documented subset. Expected new dependencies: DOT and its transitive `oauthlib`, `jwcrypto`, `requests`.

**Flows.**
- Browser apps (Moab, Canopy, later product Agora): authorization code + PKCE, **confidential clients**. The app keeps its own server-side session after login.
- Machine consumers (Canopy reading locations): client-credentials with narrow scopes (`locations:read`, `notifications:resolve`). Canopy is one central instance serving many tenants, so its service account is the one deliberate cross-tenant reader: it carries an explicit tenant scope list, and every call is logged (R6).
- Anonymous or kiosk use stays inside each app. Moab's `anonymous` role and kiosk mode never touch the IdP.

**Claims (v1), per audience.** Access tokens live 10 minutes or less; ID tokens 5 minutes.

```
sub, iss, aud, exp, iat, auth_time, email, name
stemcell: {
  v: 1,
  tenant: { id, slug },
  rbac_ver: <int>,
  apps: [ "agora", "moab" ],                 # tenant-adopted apps (icon bar, 5.7)
  nodes: { <node-id>: { name, code, kind, parent } },   # only the nodes referenced below
  grants: [ { module, role, node, via } ]    # via = node holding the grant when inherited
}
```

The IdP **expands inheritance** itself: a corporate grant appears as one row per site, with `via` pointing at the corporate node. Apps check `(module, node)` membership and never need the tree. Only grants for modules owned by the audience app are included (Moab does not see Agora's modules). At about 30 sites the claim is a few kilobytes, which is fine for a server-side session. Alternative: emit raw grants and let each app walk the tree. It gives smaller tokens but forces three codebases to re-implement inheritance, so I rejected it.

**Session and revocation (#25 open question).** The IdP holds an SSO session (idle and absolute lifetimes). Each app holds its own session and re-validates it by redeeming a rotating refresh token server-side every few minutes; a failed refresh ends the app session. This bounds the effect of a revocation or deactivation to the access-token lifetime with no back-channel machinery. Back-channel logout is a K4 item if DOT lacks it (R1). RP-initiated logout ends the SSO session.

**Staleness and outage.** A role removed in Agora takes effect in each app within the token lifetime (minutes); this is a documented property, not a bug. If the IdP is down, apps keep working until their session's refresh deadline, then fail closed, except their own anonymous surfaces (R3).

**Signing keys.** An RSA key from the secret store (`manage.py oidc_keygen` run by the deploy step), a `kid` in the JWKS, and rotation by publishing two keys during an overlap window. A rotation drill is a K4 exit item.

**Passwords and MFA.** Django's default hasher. This matters for the Moab migration: importing Moab's password hashes only works if the format and iteration counts match (S4 verifies; otherwise users reset). TOTP for admin-class roles is K4. A login throttle (per account and per IP, in the database) is S1; I recommend against an extra dependency for it.

**Step-up authentication.** The product tier's electronic batch record will probably need an operator to re-authenticate at sign-off. OIDC already has this (`prompt=login` and `max_age`, with `auth_time` in the token). The plan only requires the provider to honor it from K1, which is cheap now and costly later. This rests on an assumption: compliance requirements are still a discovery item in #53.

### 5.5 CRM locations

- **One table**, `Location`, with a `kind`: `production_site`, `facility` (offices, warehouses, HQ), `customer_site` (a ship-to place). Kinds are an extensible code-level registry, not a table.
- Fields: stable immutable `id` (UUID, what Canopy stores for gateway binding), `code` unique per tenant, name, structured address with ISO country, optional lat/lon, IANA timezone, receiving notes, active/archived status. Child tables: `LocationContact` (shipping contacts only, with no sales fields) and `LocationExternalRef(location, system, ref)` for the invoicing system's customer or ship-to ID and other systems.
- **Production site = same row plus constraints**, enforced in the service layer and backed by database check constraints keyed on `kind`: a linked org node of kind `site`, complete address, timezone, a plant code unique per tenant, never deleted (archived only), and `kind` immutable once anything references the site. **The exact constraint list is a gap**; the above are my proposal, to be confirmed against Charlie and the original Canopy (open question Q1). If production sites later need many extra attributes, a 1:1 `ProductionSiteProfile` table is the upgrade path.
- **Link to the org tree (A2).** `Location.org_node` is nullable and unique. Every `production_site` and `facility` that is an operating site has one; customer sites have none. Notifications and RBAC resolve on the org node; Canopy and orders resolve on the location. `locations.services.create_site` creates both atomically via `tenancy.services`.
- **Who may edit.** Operating sites (org nodes) are platform-created, per the ruling. Other locations are managed by tenant users holding `agora.locations:manager` over the relevant subtree. Self-service site creation for tenants is out of scope; I would add it as a request flow later, not as delegation.
- **What the kernel does NOT store**: gateway bindings, tags, SKU links. Those are Canopy's (#53: the tag↔SKU link lives in Canopy; SKU is the shared identifier). Agora only guarantees the location ID is stable and queryable.
- **Customers (a Party entity) are not in K2.** Billing identity for the invoicing seam needs a customer account concept ("drives orders to external invoicing"). Build it with the orders tier, where its shape is known, rather than guess it now; it attaches by a later nullable FK. This is the one place the kernel CRM is knowingly incomplete (Q2).
- **API for Canopy.** Read-only, versioned (`/api/v1/locations/…`), authenticated by client credentials. **Recommendation:** no machine API before K2. Adopt DRF with the K2 locations API, since Canopy is then a named consumer and DRF buys pagination, a schema Canopy can code against and auth/permission classes. If you prefer minimum footprint, plain Django JSON views remain viable for two read endpoints.

### 5.6 Notification substrate

- **Topic catalog** (in the repo file with roles): `key`, owning module, `audience_roles` (the roles who may receive it), description. Topics are central data because Canopy and Moab are separate deployments and cannot register code into Agora.
- **Subscription** = `(user, org node, topic, channel)`, unique, with `channel` as `email` initially. **Opt-in, exact node, never inherited**: a corporate user who wants site A's alerts subscribes at site A, and one who wants both subscribes twice. Access inherits; subscriptions do not (ruling).
- **Resolver**: `resolve(topic, node)` returns the users with an active subscription at exactly that node, who are still active, and who **still hold an `audience_role` at that node** (checked at resolve time, so revoking access silences a subscription without a cleanup job). A user cannot subscribe somewhere they have no effective access.
- **Delivery**: Agora's own events (invites, resets, later in-app order notices) go through a database **outbox** drained by a Render cron job. No Celery and no Redis; the pattern Moab already runs cron on. Alert-class events from Canopy or the workflow product are **not** delivered by Agora: Canopy reads the resolver output (`notifications:resolve`) and generates Grafana contact points and routes from it, per #51 decision 3 and #52 item 4. The resolver returns only what delivery needs (address and channel); it is a PII flow and is access-logged (R6).
- **Not carried over** from the original Canopy: business hours, holidays, cooldowns, digest and pending-email state. Those belong to alert delivery, which this tier does not own.
- Email needs a real provider with SMTP credentials supplied in the secret store, which is an infrastructure item (Q4). Django's SMTP backend is sufficient.

### 5.7 Suite registry and the icon bar

The icon-bar ruling (#53, Dec 7) needs each deployment to serve `/.well-known/stemcell-suite.json`, with adoption state per tenant. The kernel is the natural home of both facts: `TenantApp(tenant, app_key)` is adoption, and `oidc` serves the registry. **Recommendation:** the well-known document describes which suite apps exist and where (deployment-level, anonymous); per-tenant adoption travels in the `apps` claim. The ruling says adoption comes "from the deployment's suite registry", which is compatible, but it does not say how the browser extension learns a tenant before login. Flagged as Q5; low risk, small surface.

---

## 6. Data model sketch

External identifiers (`sub`, node, location, tenant) are UUIDs. Internal tables use the repo's `BigAutoField`. All timestamps UTC. "T" marks a tenant-owned table (carries `tenant_id` and the scoped manager).

| App | Table | Key columns and constraints |
| --- | --- | --- |
| tenancy | `Tenant` | id, slug (unique), name, `kind` (`platform` / `customer`), status |
| tenancy | `OrgNode` (T) | id, tenant, parent (null for the root only), `kind`, code (unique per tenant), name, path, depth, status. One root per tenant (partial unique index); parent in the same tenant; v1 depth check |
| tenancy | `TenantApp` (T) | tenant, app_key; unique |
| tenancy | `Entitlement` (T) | tenant, module_key, node (null = whole tenant), starts/ends |
| accounts | `User` | id (= `sub`), tenant, email (case-insensitive, globally unique), display name, password, is_active, invited_at, activated_at, last_login. **Custom model from the first migration. No `is_staff`/`is_superuser`.** |
| accounts | `Invitation` (T) | user, token hash, expires, invited_by |
| access | `Module`, `Role` (catalog mirror) | module(app_key, key); role(module, key, label, `tenant_grantable`, `can_grant`, `grants_modules`, `identity_class`) |
| access | `Assignment` (T) | user, node, role, created_by, created_at, source; **unique (user, node, role)** |
| access | `AuditEvent` (T, append-only) | at, tenant, actor, actor_tenant, action, subject_user, node, role, before/after (JSON), request_id. Trigger blocks UPDATE/DELETE |
| access | `TenantRbacVersion` (T) | tenant, version |
| locations | `Location` (T) | id, tenant, org_node (null, unique), kind, code (unique per tenant), name, address, country, lat/lon, timezone, receiving_notes, status. Check constraints per kind |
| locations | `LocationContact` / `LocationExternalRef` (T) | location, ...; external ref unique per (system, ref) |
| notifications | `Topic` (catalog mirror) | key, module, audience_roles, description |
| notifications | `Subscription` (T) | user, node, topic, channel, active, created_at; **unique (user, node, topic, channel)** |
| notifications | `Outbox` (T) | topic, node, recipient, channel, payload, status, attempts, available_at, sent_at |
| oidc | DOT tables (Application, tokens, grants) | managed by DOT |
| oidc | `SuiteClient` (declarative mirror) | client_id, app_key, redirect and post-logout URIs, audience modules |

---

## 7. Skinny standalone packaging

**Requirement (ruling):** a partial-stack deployment (Moab only) gets central identity without the product tier, and the skinny app still carries CRM and RBAC UI.

**Shape.** The kernel is a complete deployable on its own: `tenancy`, `accounts`, `access`, `oidc` (K1), plus `locations` (K2) and `notifications` (K3), over `core`. It is **the** Agora deployment until product apps exist. Today the scaffold's `config.settings` is the kernel edition and nothing needs to change.

**When the first product app lands (after #52),** a literal `INSTALLED_APPS` for the product edition is added as its own settings module (`config/settings_full.py`), and the registration test is generalized so that parity and honesty are checked **per edition file**: every on-disk app is in at least one edition; each edition's list is a literal and ungated; the kernel edition contains no product app. Module presence is then still decided by a literal list, now chosen by which settings module a deployment runs. This changes a CI-enforced rule, so it needs the owner's sign-off (A11). The alternative, a separate repo for the kernel, keeps ARCH-12 untouched but splits releases and makes the kernel a published dependency; I recommend against it unless the owner prefers it.

**Layering contract (add in S1, before any product code exists).** An import-linter forbidden contract: kernel apps may not import product apps. It makes "the skinny build is closed" a CI guarantee rather than a convention.

**Product tier as a client.** Product Agora authenticates as an OIDC client of a kernel instance, the same as Moab and Canopy (#53: "the batch app" is on the client list). Co-hosting the kernel inside the product process would save a service for single-product customers but needs two implementations of one claims adapter (in-process and token-based) and a test matrix over both. The product tier is gated on #52 anyway, so deferring costs nothing. **Recommendation: defer co-hosting**, design the claims contract so an in-process adapter is a small addition, and revisit with the first product deployment.

**Deployment (stub today).** The `render.yaml` stub is already a web service, a managed Postgres and an env group; the kernel adds: a **cron** job for the outbox, expired-token cleanup (`cleartokens`) and audit housekeeping; secrets for the signing key and SMTP; a stable custom domain for the issuer (the `iss` URL must never change). Plan sizes, the topology (A1) and first-admin bootstrap stay open items for the deploy ticket. First-admin bootstrap should follow Moab's `bootstrap_first_admin` pattern, creating the platform tenant and the first `platform_admin`, with the initial credential supplied through the secret store.

**Moab-only deployment.** A kernel instance with one customer tenant (jungleSTEM itself is the natural first tenant: Moab today serves the factory's own devops and finance data) and Moab as the sole client. Shipping K1 is exactly this.

---

## 8. Boundary to the engine tier (ZEN + SpiffWorkflow, later)

The kernel does not integrate or anticipate an engine. It publishes a stable surface the product tier can build on, held steady by contract tests so the engine decision (#52) does not force kernel changes:

1. **Identity and grants**: `claims v1` and its JSON Schema (published in `docs/schema/`). Product models carry `tenant_id` and, where they belong to a site, `node_id`; a helper returns the node ids a claim set may see for a module.
2. **Task assignment by role and node**: `access.services.users_with(role, node)`, so a human task "QC sign-off at site A" resolves through the same inheritance as everything else.
3. **Locations**: `get_production_site`, `list_locations`; production runs reference a location by its stable UUID.
4. **Event recipients**: the product emits events to Canopy (#52), and Canopy asks the resolver who to notify; the product does not call a notifier in Agora.
5. **Audit identity**: stable `sub`, deactivate-never-delete (A15), `auth_time` and step-up honored (5.4), so a workflow's audit trail can serve as the electronic batch record.
6. **Reserved vocabulary**: module keys for `orders`, `production`, `formulation`, `inventory` are added to the catalog when the product tier starts; catalog sync is additive, so there is no need to reserve them early.

Out of scope here: process definitions, decision tables, instance state, order/production schemas, and the workflow-significance and correlation design (which #52 assigns to the engine work).

---

## 9. Build sequence

Each step is independently mergeable and deployable. Sizes are relative: S (days), M (1-2 weeks), L (3+ weeks). Releases are the points where something usable ships.

| Step | What | Depends on | Exit criteria | Size |
| --- | --- | --- | --- | --- |
| **S0** | **Decide and spike.** Get answers to A1, A2, A6 (and the rest as available). Run the OIDC library spike against the 5.4 checklist. Pick one RP library for suite clients. Decide the ARCH-12 amendment timing. Record outcomes as a comment on #25 and #53 and a short ADR here. | none | Written decisions; DOT (or Authlib) confirmed against the checklist; conformance result or documented gap list | S-M |
| **S1** | **Foundations.** `tenancy` and `accounts` with the custom user model from the first migration (the scaffold deliberately deferred it); platform tenant and first-admin bootstrap; login, logout, reset, invite; session hardening and login throttle; the layers contract and the cross-tenant leak-test harness; transactional email; a Render staging deploy. | S0 | Staging runs; a platform admin can create a tenant and tree and invite a user; leak harness is in CI | M |
| **S2** | **Access.** Catalog file and `sync_catalog`; assignments; effective grants; the delegation policy and its invariant and property tests; the audit trail with the immutability trigger; entitlements; the platform console and the tenant-admin UI. | S1 | A tenant owner can staff two sites with no jungleSTEM involvement; every rule in 5.3 has a failing-then-passing test; audit is tamper-evident | L |
| **S3** | **OIDC provider and the suite registry. Release K1 = the skinny standalone.** `oidc` wrapping DOT, claims v1, clients declared in a file, key generation and rotation, step-up support, the well-known registry, a reference client in tests, the client recipe for suite apps. | S2 | A fake RP completes code+PKCE, gets the right per-audience grants, loses access within the TTL after revocation; the rotation drill passes | L |
| **S4** | **First consumers.** Moab becomes an OIDC client under the jungleSTEM tenant: shadow user rows keyed by `sub` (so per-user preferences survive), password-hash import if compatible, anonymous/kiosk untouched. Then stemcell-canopy. Work lands in those repos; this step is the K1 acceptance test. Runs in parallel with S5 and S6. | S3 | Moab logs in through Agora; its owner/operator roles come from claims; no local credentials remain | M each |
| **S5** | **CRM locations. Release K2.** Location model, kinds and production-site constraints, contacts, external refs, the platform-created-site flow, tenant location UI, the read API for Canopy (DRF here, per 5.5), service-account client credentials. | S2 (S3 for the API) | Canopy can read and bind a site by stable ID; production-site rules enforced at the DB | M |
| **S6** | **Notification substrate. Release K3.** Topic catalog, subscription UI (opt-in per node), resolver and its API, outbox and email for Agora's own events. | S2 (S3 for the API) | A corporate user does not receive a child site's topic until opting in at that site; revoking access silences it | M |
| **S7** | **Hardening. Release K4.** TOTP for admin-class roles; back-channel logout if DOT lacks it; key rotation drill; a cross-tenant penetration pass; backup and restore drill; audit export; evaluate Postgres row-level security; availability plan (R3). | S3, S5, S6 | Ready for a second customer tenant | M |
| **S8** | **Engine-boundary freeze.** Contract tests over the surface in section 8; decide co-hosting; amend ARCH-12 per A11 with the first product app. **Do not start before #52 concludes.** | S7, #52 | Product tier can begin against a frozen surface | S |

Order logic: S2 before S3 so the provider has something to say; S3 is the first externally useful release (Moab-only deployments are unblocked by K1). S5 and S6 are independent of each other and could be built in parallel by separate seats after S2. S4 is the real test: no customer tenant onboards before Moab has run on the kernel (R2).

---

## 10. Risks

| # | Risk | Impact | Mitigation |
| --- | --- | --- | --- |
| R1 | DOT is under-maintained or lacks a feature we need (back-channel logout, JWT access tokens, bugs under multi-client load). | Protocol-level rework late. | S0 spike with a fixed checklist; the OIDC surface sits behind `oidc.services` so the library is replaceable; Authlib is the pre-qualified fallback. |
| R2 | A cross-tenant leak: one missed filter exposes a customer to another. | Catastrophic for a SaaS. | Scoped managers, a model-walking contract test, the leak matrix in CI, a penetration pass in K4, RLS evaluated in K4; the platform and audit tables get the same tests. No customer tenant before jungleSTEM dogfooding. |
| R3 | The IdP becomes the single point of failure for Moab and Canopy. | An IdP outage logs everyone out of the suite. | Refresh-deadline grace (sessions survive an outage up to the deadline); anonymous surfaces stay local; managed Postgres backups; health check and alert; a stated availability target is an owner call (Charlie ruled this a pricing cost, not a technical one). |
| R4 | Delegation bugs: a tenant admin can reach a role or tenant they should not. | Privilege escalation inside a customer. | One policy function, catalog invariants in CI, a property-based test, an append-only audit, last-owner protection. |
| R5 | Claim staleness: a revoked role works for up to a token lifetime. | Short-lived over-access. | 10 minute access tokens, server-side refresh rotation, `rbac_ver`; the window is documented and accepted as a property. |
| R6 | Cross-tenant service accounts (Canopy) and the resolver return PII (email addresses). | A broad credential. | Scope lists on each service account, narrow scopes, access logging, rotation through the deploy flow. |
| R7 | Moab password hashes are not importable, or per-user preference FKs break. | Migration friction for Moab users. | Shadow-user pattern keyed by `sub`; S4 verifies the hasher match first; otherwise users reset once. |
| R8 | Scope creep in the CRM UI toward sales features, or in notifications toward an alert engine. | Footprint and time. | The "not building" list (section 4); a rule that anything alert-like routes to Canopy/Grafana. |
| R9 | Zero-manual-tokens depends on deploy tooling that does not yet exist; the first client secrets and signing key would be hand-placed. | A manual step leaks the principle. | Declarative clients plus a deploy-time generator (A12); until the tooling exists, a documented one-time ceremony recorded in the work log. |
| R10 | Email deliverability (invites, resets) with no provider chosen. | Users cannot onboard. | Pick a provider at S1; SPF/DKIM on the issuer domain; the outbox retries. |
| R11 | The ARCH-12 amendment is mishandled and weakens the "no flags" rule. | Erodes an enforced doctrine. | Do it with owner sign-off, per-edition literal lists, and the detector self-tests kept. |
| R12 | User and email enumeration across tenants. | Tenant boundary leak. | Uniform invite responses (A9). |

---

## 11. Dependency ledger (footprint)

| Dependency | When | Reason | Alternative |
| --- | --- | --- | --- |
| `django-oauth-toolkit` (+ `oauthlib`, `jwcrypto`, `requests`) | S3 | The OIDC provider | Authlib; rejected: hand-rolled |
| `django.contrib.auth` and `sessions` (Django built-in; scaffold deliberately omitted them) | S1 | User model, sessions, hashers | none |
| Django Rest Framework | S5 | Canopy as the named consumer of the locations API | plain JSON views |
| An RP library for suite clients (in Moab and Canopy repos) | S0/S4 | Verify tokens, run the code flow | Authlib client |
| TOTP library (small) | S7 | MFA for admins | none |
| SMTP provider (service) | S1 | Invites and resets | none |

Not adopted: `django-treebeard`, Postgres `ltree`, `django-axes`, Celery/Redis, `django.contrib.admin`, `django-guardian`. Each can be revisited if a measured need appears.

---

## 12. Open questions for Charlie and the committee

Beyond the ambiguities in section 3:

- **Q1.** What exactly constrains a production site (the "additional constraints")? My proposal is in 5.5; the original Canopy never made this distinction, so there is no precedent to copy.
- **Q2.** Do we need customer accounts ("Party") in the kernel CRM, or only when orders land? My default is the orders tier.
- **Q3.** Does Charlie want module licensing per tenant or per site (A10)? Affects pricing as much as schema.
- **Q4.** Which email provider and sending domain? Who owns the issuer domain (the `iss` URL is permanent)?
- **Q5.** How does the browser extension learn a user's tenant before login (5.7)?
- **Q6.** What availability target does the IdP carry, given that it sits under every suite app (R3)?
- **Q7.** Will enterprise customers need to bring their own IdP (Entra, Okta) rather than use Agora passwords? Not needed for EB, but it decides whether Agora is eventually a broker.
- **Q8.** What retention and erasure policy applies to deactivated users who signed batch records (A15)?

---

## 13. What happens next

1. The committee compares the seats' proposals and settles section 3's A1, A2 and A6.
2. S0 runs as its own small PR set (the spike write-up and an ADR); no kernel code merges before it.
3. S1 then starts from this plan, with the sizes above as a starting estimate, not a commitment.
