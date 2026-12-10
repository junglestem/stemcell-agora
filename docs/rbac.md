# Identity, org tree and access (the policy path)

Authority: the kernel committee report as amended by the owner's Dec 7 rulings (jstem-devops #53), the Dec 8 ruling that removed the in-app platform layer (stemcell-agora#21) and the owner's Dec 9 permissions model (stemcell-agora#48, [below](#the-permissions-model)); where they differ, the rulings win. This page is the model as built (`apps/tenancy`, `apps/accounts`, `apps/access`).

## Shapes

- **Tenant**: the hard boundary. A client company is a tenant. One suite instance serves one client, so an instance normally holds exactly one tenant; the entity stays because membership and the delegation boundary hang off it.
- **Org tree**: per tenant, three levels: the corporate root (the tenant company), client companies and tenant sites directly under it, and client sites under a client company. A database trigger enforces the shape, the same tenant, and that a node never moves or changes kind.
- **User**: one global identity (UUID `sub`, case-insensitive unique email), created in the first migration of a custom user model. **Never deleted**, only deactivated; the database refuses `DELETE`. **Membership** ties a user to a tenant (a person can belong to several) and is itself ended, not deleted.
- **Grant**: user × org node × **named per-module role** (`agora.tenant_admin`; the client-app roles such as `moab.operator` are retired as grantable, see below). Roles come from the central catalog `apps/access/catalog.toml`, a repo file changed by pull request. A grant is valid only while the node, the tenant and the user's membership are active.
- **There is no platform layer.** The **tenant owner** (`agora.tenant_owner`) is the top in-app authority. No role, permission, tenant or console scope sits above a tenant, nothing reaches across tenants, and no admin boolean exists anywhere (architecture tests assert the absence of each: `config/test_kernel_arch.py`). Who absorbed what the platform tier used to do:

  | Function | Now |
  | --- | --- |
  | Create a tenant and its first owner | **Deploy-time provisioning from the CLI**: `manage.py bootstrap_tenant` ([deploy.md](deploy.md)). Runs once, refuses when any tenant exists, writes one actor-less audit entry. No UI, no service another module may call. |
  | Retire or restore a tenant | Infrastructure (the shell). Not an in-app act. |
  | Create and retire operating sites | The tenant owner (`identity.sites.manage`). |
  | Deactivate and reactivate an account, correct or pseudonymize a name | The tenant owner (`identity.accounts.manage`), for an account **whose authority sits entirely inside their tenant** (see below). |
  | Read everything / act across tenants | Nobody. Each audit trail is one tenant's. |
  | jungleSTEM's own in-app access | **The tenant owner seat itself**, held by the one jungleSTEM account (owner ruling, Dec 9: the named membership IS the owner; this supersedes the Dec 8 framing of a named `tenant_admin`). jungleSTEM's other access is infrastructure: Render, the repo, management commands, [break-glass](breakglass.md). |

## Semantics

- **Access implies downward.** A role at a node is the same role at every active descendant, never up or sideways. There are **no deny rules** in v1. The resolver expands this once (`apps/access/resolver.py`); tokens and the sync feed carry the expanded result ([schema/claims-v1.md](schema/claims-v1.md)).
- **Named roles with `can_grant` ceilings and the envelope.** A role lists the roles its holder may assign and revoke, and an actor may assign only a role whose permissions they hold themselves at that node. The catalog is checked at load and by tests: the lists are closed under delegation, every grantable role sits inside its granter's permissions, no role has a scope or reach beyond its own tenant, and the owner holds every permission and cannot be granted. (The Dec 8 line "administration does not imply use" is superseded: the owner and the administrators hold business-data rights, see below.)
- **Delegated administration stays inside the subtree.** A tenant owner administers their tenant; a site administrator only their site and below. The tenant boundary is hard: a tenant admin cannot see, grant to or reference another tenant's nodes or users, and gets a 404, not a refusal that reveals existence.
- **No self-escalation.** Changing your own grants or membership is always refused, and an authorization failure is reported before any structure check, so the reason cannot be used to probe.
- **The owner is single and immutable.** There is one owner seat per tenant, made at deploy time; no role can grant it. Nobody (administrators included) can grant to, revoke from, end the membership of or deactivate the owner account (`owner_immutable`). The last-owner guard stays as a second lock. Rotating the owner is a deploy-time act, not an in-app one.
- **Account lifecycle follows the hierarchy.** A tenant owner may deactivate and reactivate an account (never delete it: the identity remains the audit anchor, and deactivation revokes tokens and ends sessions) when the account's authority sits **entirely within their tenant**: its only active membership is in that tenant and it holds no grant anywhere else. An account that also reaches another tenant is refused (`outside_tenant`). Never self. Every such change is audited in the owner's tenant.

## The permissions model

The owner's Dec 9, 2026 model (stemcell-agora#48 and its addenda), expressed in the existing grant graph (user × org node × role) and the catalog (`apps/access/catalog.toml`). It adds roles, a company level in the tree and a few guards; it replaces no machinery. **Moab and Canopy now read it from the claims** (Option A, owner ruling Dec 9, 2026): the token, `/userinfo`, the sync feed and the push carry each user's `tier` (highest of the six held) and inheritance-expanded `rights` (`view`/`update`/`create`/`delete` to node ids), built once by `apps/oidc/claims.py` from the same permissions the console uses, and the apps enforce `node_id in rights[verb]`. Canopy's reach is the tenant owner and the tenant administrator, view only; Moab's is every tier with read access, view only; entitlement (back-channel login, reset, the feed's `password_hash`) follows that reach. The `canopy.*` and `moab.*` roles are no longer grantable by anyone (not in any `can_grant`, an invariant); rows stored earlier are not migrated, stay readable in the legacy `grants` claim, add nothing to `rights`, and can still be removed (`Authority.can_revoke`). See [schema/claims-v1.md](schema/claims-v1.md).

**Structure.** One tenant per stack. The tenant company is the root, a special case of a company; client companies sit under it, and client sites under them. Tenant sites sit directly under the root. The side of a site is the shape of the tree (`tenancy.node_class`), never a flag. Operator grants sit once at the root; inheritance covers every descendant; a check with no resource evaluates at the root (`access.can(actor, tenant, permission)`); there is no blanket bypass (the owner simply holds every permission).

| Tier | Where granted | Business data (orders, products, locations, client users, companies …) | Configuration, logs | Export |
| --- | --- | --- | --- | --- |
| Tenant owner (the one jungleSTEM account) | root | full CRUD everywhere | read, manage | business data and configuration (never code) |
| Tenant administrator | root | full CRUD everywhere, client companies and sites included | read-only; logs | business data only |
| Tenant site manager | a tenant site | CRUD at their site; read everywhere else | read-only at their site; their site's logs | none |
| Tenant site user | a tenant site | read and write (not create, not delete) at their site; read everywhere else | none | none |
| Client manager | a client company | read across the company's sites | none | none |
| Client site user | a client site | read at the assigned site only | none | none |

All tenant accounts reach client sites: the catalog's `tenant_read` gives every tenant-side role read across the whole tenant, once, wherever the role is held (no per-node duplication, never write). Clients are read-only, full stop: a client-side role carries `data.view` and nothing else, a client-side account is cut down to read at evaluation whatever is stored, and a client account is granted no tenant role and no app role.

**Per-user overrides** (the user edit screen). The tier is the default; an admin adds a right at a place with a `right_*` role (read, write, create, delete), which is an ordinary audited grant. Overrides only add (no deny rules). The envelope rule: you assign only what you hold, at the place you hold it, so tenant administrators operate globally and site managers inside their site. A client user's one override is more client sites inside their own company (`other_company` otherwise); no rights controls exist for them.

**Site-kind rules** (`apps.locations.services`). Tenant sites (production site, facility) produce and hold inventory and never receive shipments; client sites only receive. `production_sources`, `receiving_locations`, `require_association_site` and `require_receiving_site` hold the rule for every dropdown and association (production sources and all product, order and shipment associations are tenant sites only; shipments go to client sites). The pairing of a location kind with its node's place in the tree is also a database trigger.

**Account rules.** An account is tenant-side or client-side, never both (`side_conflict`, `client_read_only`). Accounts are deactivated, never deleted; Agora is the only writer.

**Export.** `access.require_export(actor, tenant, category)`: tenant administrators export business data; configuration only by the owner; code never.

**Notifications** (`apps.notifications`). Agora raises and delivers business events only; device telemetry is Canopy's. Subscriptions are opt-in per site and per event type, at the person's own level, individually switchable, and never inherited from a company or the root. The profile bell is the master switch: it silences delivery without touching the subscription set. A subscription delivers only while the person can still read the site.

**Admin logs** (`apps.logs`). Status changes, notifications, sign-offs and system events, written through `logs.services.record`. Read-only in the console (`/logs/`, needs `logs.view`), as a rolling 48-hour window; kept 12 months and trimmed by `manage.py trim_logs` (a database trigger refuses any other delete and every update). They are the business-process audit trail as well as a troubleshooting aid.

**Upgrading an instance.** `access.0004` converts grants of the retired roles (`locations_viewer` to `right_view`; `locations_manager` to the three write rights; a `tenant_admin` held at a site to `site_manager`), one actor-less audit entry per change. An instance with more than one owner grant (the old model allowed it) keeps them until the owner decides which seat stays; nothing new can be granted.

## One policy path, one audit

Every grant, membership, user-lifecycle, tenant and structure change goes through `apps.access.services` (and locations through `apps.locations.services`, which calls it). Nothing else may call the policy-free primitives in accounts and tenancy: an AST test fails the build if it does. Each change writes an `AuditEntry` (actor, tenant, target, node, action, detail) **in the same transaction**; the actor-less exceptions are the deploy-time `bootstrap.tenant` entry and the upgrade migration's entries (`detail.via = "migration"`). Rows written before stemcell-agora#21 may carry `cross_tenant: true` and a platform `actor_tenant`: they are history and are not rewritten; the audit table is append-only (the database refuses update, delete and truncate).

The identity feed does not rely on this discipline alone: database triggers record a feed change for any write that touches identity, whichever code made it ([sync-feed.md](sync-feed.md)).

## Locations

One location model; Agora is the system of record. **A production site is a location type, nothing more** (`kind` is `production_site`, `facility` or `customer_site`). Operating sites (production site, facility) have a 1:1 org node created in the same transaction, which is how grants reach them; customer sites have no node. Downstream associations (gateways, workflow instances, constraints) belong to later tiers and are not on the entity. Rows are archived, never deleted.

Locations are business data and follow the model's verbs: read is `data.view`, edit `data.update`, create `data.create`, archive `data.delete`, each at the location's own node. `identity.sites.manage` (the tenant owner) still creates and retires the tenant's own sites; client companies and client sites are the administrators' (`data.create`/`data.delete`). The retired `locations_manager`/`locations_viewer` roles were converted by `access.0004` into the equivalent rights.

## Units (application configuration)

`units.view` (tenant owner and tenant administrator) reads units, containers and quantity patterns; `units.manage` (the tenant owner alone) authors them. Both are checked at the corporate node, and a tenant administrator is therefore read-only. They sit alongside #48's `config.*` permissions as ordinary catalog permissions. See [units.md](units.md), including where the #48 tier model slots in.

## The console

One HTMX UI, `apps.console`, at tenant scope only, at the root of the stack's subdomain (`/`, `/people/`, `/sites/`, ...): the stack's one tenant is resolved from the deployment (the oldest tenant row, the one `bootstrap_tenant` made), never from the URL. Old `/t/<slug>/...` URLs redirect to the same path without the prefix. The rail runs top to bottom **Home, People, Sites, Companies**, then the other sections the viewer may open (Units, Logs), and **Audit** last (owner direction, stemcell-agora#54). **Companies** (`/companies/`) is its own section: the tenant company and the client companies, with create and retire; **Sites** (`/sites/`) is the one place sites are listed and added (there is no separate Locations page, stemcell-agora#80). It lists tenant and client sites, each with the company it is linked to, and customer sites (ship-to addresses: name and address, no company, no org node, time zone stored as UTC), shown with company "none" and retired with the same Retire button. A new tenant or client site (`POST /sites/create/`) picks its company from a dropdown of the Company list (never typed) and its time zone from a dropdown of IANA zone names (`locations.timezone_names`, stored as the zone name, times shown in the site's zone); a customer site is added from its own form (`POST /sites/customer/create/`). Both forms are gated by the same `data.*` verbs as before. The link chain is user to site to company; a customer site sits outside it. A control the viewer's authority does not allow is **not rendered**; it is not disabled or greyed. A test asserts that no page carries a `disabled` attribute and that owner-only controls are absent for everyone else. There is no platform scope and no Django admin.

## Email

Transactional email goes through the outbox only (`apps.outbox`): the policy path enqueues in its own transaction; the `send_outbox` command drains with row locks, backoff and a bounded number of attempts, and scrubs the body after sending. Only `apps.outbox` imports Django's mail module.

## Not in K1 (deferred on purpose)

Licensing or entitlements (owner ruling: billing lives outside the app); TOTP/2FA; a locations machine API and DRF; token introspection; deny rules; pruning of the feed log.

## Upgrading an instance that was bootstrapped with the platform layer

Migrations `access.0003_retire_platform_layer` then `tenancy.0003_remove_is_platform` run with the normal deploy (`migrate` is the pre-deploy step). They retire the old construct as **data**. What `access.0003` does depends on the shape of the instance (stemcell-agora#32):

**A. The platform tenant sits alongside a separate client tenant** (the case the removal was written for). Nothing is minted:

- every grant of `agora.platform_admin` / `agora.platform_support` is revoked (one actor-less audit entry each, `detail.via = "migration"`);
- every active membership in the platform tenant ends (audited), and the platform tenant and its corporate node are **retired**, not deleted (audit rows reference them);
- the `is_platform` column and its uniqueness constraint are dropped. The tenant stays in the database as an ordinary retired tenant (slug `platform`) and appears in the identity feed as `is_active: false`; the tenant object no longer carries `is_platform` ([sync-feed.md](sync-feed.md));
- the client tenant, its owner, its grants and everything else are untouched.

The first platform administrator's account survives intact (same id and `sub`, still active, still able to sign in, full audit history) but holds **no standing**: no membership, no grant, no tenant visible in the console. Nothing converts them into a client-tenant member. If jungleSTEM needs in-app access, the client's tenant owner invites them and grants `agora.tenant_admin`.

**B. The platform tenant is the only tenant** (a single-tenant stack bootstrapped with `bootstrap_platform`, where the client's own tenant carried the platform flag; jungleSTEM's own stack). The tenant is **converted**, not retired, because retiring the only tenant leaves no owner, no members and no way back in the app:

- the tenant, its corporate node, every membership and every grant of a role that still exists stay exactly as they are (for example `moab.owner`);
- each `agora.platform_admin` grant is **replaced** by `agora.tenant_owner` at the corporate node, granted by no one, as `provision_tenant` does at bootstrap (a revoke and an add, both audited). Same person, same standing, minus a reach above the tenant that no longer exists; nobody else gains anything;
- each `agora.platform_support` grant is revoked and replaced by nothing (the person keeps their membership);
- the reserved slug `platform` becomes one derived from the tenant's name, or the tenant id when the name slugifies to nothing or to `platform` (the tenant id itself is unchanged), the platform flag is cleared, and one `tenant.convert` audit entry records it.

`bootstrap_tenant` refuses on an upgraded instance (a tenant exists).

### An instance that already ran the original migration (stemcell-agora#32)

Version 1 of `access.0003` treated path B like path A: on the jungleSTEM stack (Dec 8, 2026) it retired the only tenant, revoked the owner's grants and ended the memberships. Migrations do not re-run, so an instance in that state is repaired from the shell, once:

```
python manage.py restore_sole_tenant [--slug …] [--owner-email …]
```

It reads what the migration recorded in its own audit rows and undoes it, in one transaction: the tenant and corporate node are reactivated, the memberships the migration ended come back (a person who had already left before it ran stays gone), the grants it revoked are re-made (`agora.platform_admin` as `agora.tenant_owner`; `agora.platform_support` is reported and not restored), and the reserved slug is replaced (from the name, or the tenant id when the name slugifies to nothing or to `platform`). Each change is an actor-less `management command` audit entry.

It is idempotent and conservative:

- on a tenant that is already active (hand-repaired, converted by the corrected migration, or restored once already) it changes nothing, and `--slug` and `--owner-email` are ignored, so re-running never hands back access that was revoked later and never renames or assigns an owner without a retirement record;
- two runs at once are serialised on the tenant row: the first repairs, the second re-reads the committed result, finds the tenant active and changes nothing (neither override is applied);
- it refuses unless the instance has exactly one tenant and the audit record shows the migration, not a person, retired it; both overrides run only after that check;
- if the record names no first administrator, it fails and rolls back whole rather than leave an ownerless instance; `--owner-email` names the owner (an active member, and only while the tenant has none).

An instance already repaired by hand needs nothing.
