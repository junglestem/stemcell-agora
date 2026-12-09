# Identity, org tree and access (the policy path)

Authority: the kernel committee report as amended by the owner's Dec 7 rulings (jstem-devops #53) and the Dec 8 ruling that removed the in-app platform layer (stemcell-agora#21); where they differ, the rulings win. This page is the model as built (`apps/tenancy`, `apps/accounts`, `apps/access`).

## Shapes

- **Tenant**: the hard boundary. A client company is a tenant. One suite instance serves one client, so an instance normally holds exactly one tenant; the entity stays because membership and the delegation boundary hang off it.
- **Org tree**: per tenant, a corporate root and site children (two levels; a database trigger enforces it, same tenant, and that a node never moves tenant).
- **User**: one global identity (UUID `sub`, case-insensitive unique email), created in the first migration of a custom user model. **Never deleted**, only deactivated; the database refuses `DELETE`. **Membership** ties a user to a tenant (a person can belong to several) and is itself ended, not deleted.
- **Grant**: user × org node × **named per-module role** (`moab.operator`, `agora.tenant_admin`). Roles come from the central catalog `apps/access/catalog.toml`, a repo file changed by pull request. A grant is valid only while the node, the tenant and the user's membership are active.
- **There is no platform layer.** The **tenant owner** (`agora.tenant_owner`) is the top in-app authority. No role, permission, tenant or console scope sits above a tenant, nothing reaches across tenants, and no admin boolean exists anywhere (architecture tests assert the absence of each: `config/test_kernel_arch.py`). Who absorbed what the platform tier used to do:

  | Function | Now |
  | --- | --- |
  | Create a tenant and its first owner | **Deploy-time provisioning from the CLI**: `manage.py bootstrap_tenant` ([deploy.md](deploy.md)). Runs once, refuses when any tenant exists, writes one actor-less audit entry. No UI, no service another module may call. |
  | Retire or restore a tenant | Infrastructure (the shell). Not an in-app act. |
  | Create and retire operating sites | The tenant owner (`identity.sites.manage`). |
  | Deactivate and reactivate an account, correct or pseudonymize a name | The tenant owner (`identity.accounts.manage`), for an account **whose authority sits entirely inside their tenant** (see below). |
  | Read everything / act across tenants | Nobody. Each audit trail is one tenant's. |
  | jungleSTEM's own in-app access, where needed | An ordinary **named membership in the client tenant holding `agora.tenant_admin`**: invited by the client's tenant owner, visible in their audit log, revocable by them. jungleSTEM's other access is infrastructure: Render, the repo, management commands, [break-glass](breakglass.md). |

## Semantics

- **Access implies downward.** A role at a node is the same role at every active descendant, never up or sideways. There are **no deny rules** in v1. The resolver expands this once (`apps/access/resolver.py`); tokens and the sync feed carry the expanded result ([schema/claims-v1.md](schema/claims-v1.md)).
- **Named roles with `can_grant` ceilings.** A role lists the roles its holder may assign and revoke. The catalog is checked at load and by tests: the lists are closed under delegation (nobody can mint a role stronger than their own), no role has a scope or reach beyond its own tenant, and **administration does not imply use** (tenant owner and admin carry only identity permissions, no module-use role).
- **Delegated administration stays inside the subtree.** A tenant owner administers their tenant; a site administrator only their site and below. The tenant boundary is hard: a tenant admin cannot see, grant to or reference another tenant's nodes or users, and gets a 404, not a refusal that reveals existence.
- **No self-escalation.** Changing your own grants or membership is always refused, and an authorization failure is reported before any structure check, so the reason cannot be used to probe.
- **Last-owner guard.** The last tenant owner cannot be removed or deactivated, by anyone: there is no one above them to do it. Replace an owner by adding a second one first.
- **Account lifecycle follows the hierarchy.** A tenant owner may deactivate and reactivate an account (never delete it: the identity remains the audit anchor, and deactivation revokes tokens and ends sessions) when the account's authority sits **entirely within their tenant**: its only active membership is in that tenant and it holds no grant anywhere else. An account that also reaches another tenant is refused (`outside_tenant`). Never self. Every such change is audited in the owner's tenant.

## One policy path, one audit

Every grant, membership, user-lifecycle, tenant and structure change goes through `apps.access.services` (and locations through `apps.locations.services`, which calls it). Nothing else may call the policy-free primitives in accounts and tenancy: an AST test fails the build if it does. Each change writes an `AuditEntry` (actor, tenant, target, node, action, detail) **in the same transaction**; the actor-less exceptions are the deploy-time `bootstrap.tenant` entry and the upgrade migration's entries (`detail.via = "migration"`). Rows written before stemcell-agora#21 may carry `cross_tenant: true` and a platform `actor_tenant`: they are history and are not rewritten; the audit table is append-only (the database refuses update, delete and truncate).

The identity feed does not rely on this discipline alone: database triggers record a feed change for any write that touches identity, whichever code made it ([sync-feed.md](sync-feed.md)).

## Locations

One location model; Agora is the system of record. **A production site is a location type, nothing more** (`kind` is `production_site`, `facility` or `customer_site`). Operating sites (production site, facility) have a 1:1 org node created in the same transaction, which is how grants reach them; customer sites have no node. Downstream associations (gateways, workflow instances, constraints) belong to later tiers and are not on the entity. Rows are archived, never deleted.

Permissions: `identity.sites.manage` (the tenant owner) creates and retires operating sites; `locations.manage` at the site's node (or the tenant root for customer locations) edits and archives customer locations; `locations.view` reads. Administration does not imply use: the owner shapes the org tree but reads and edits locations only if a locations role is granted to them by another owner.

## Units (application configuration)

`units.view` (tenant owner and tenant administrator) reads units, containers and quantity patterns; `units.manage` (the tenant owner alone) authors them. Both are checked at the corporate node, and a tenant administrator is therefore read-only. These are the first **configuration** permissions: an identity-class role may carry `identity.*` and configuration permissions (`CONFIG_PREFIXES`), which keeps *admin does not imply use*. See [units.md](units.md), including where the #48 tier model slots in.

## The console

One HTMX UI, `apps.console`, at tenant scope only, at the root of the stack's subdomain (`/`, `/people/`, `/sites/`, ...): the stack's one tenant is resolved from the deployment (the oldest tenant row, the one `bootstrap_tenant` made), never from the URL. Old `/t/<slug>/...` URLs redirect to the same path without the prefix. A control the viewer's authority does not allow is **not rendered**; it is not disabled or greyed. A test asserts that no page carries a `disabled` attribute and that owner-only controls are absent for everyone else. There is no platform scope and no Django admin.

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
