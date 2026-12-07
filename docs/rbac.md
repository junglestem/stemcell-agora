# Identity, org tree and access (the policy path)

Authority: the kernel committee report as amended by the owner's Dec 7 rulings (jstem-devops #53); where they differ, the rulings win. This page is the model as built in K1 (`apps/tenancy`, `apps/accounts`, `apps/access`).

## Shapes

- **Tenant**: the hard boundary. A client company is a tenant; so is the reserved **platform tenant**, which holds jungleSTEM's own staff.
- **Org tree**: per tenant, a corporate root and site children (two levels; a database trigger enforces it, same tenant, and that a node never moves tenant).
- **User**: one global identity (UUID `sub`, case-insensitive unique email), created in the first migration of a custom user model. **Never deleted**, only deactivated; the database refuses `DELETE`. **Membership** ties a user to a tenant (a person can belong to several) and is itself ended, not deleted.
- **Grant**: user × org node × **named per-module role** (`moab.operator`, `agora.tenant_admin`). Roles come from the central catalog `apps/access/catalog.toml`, a repo file changed by pull request. A grant is valid only while the node, the tenant and the user's membership are active.
- **Platform authority is a platform tenant holding ordinary grants** (`agora.platform_admin`, `agora.platform_support`): no admin boolean exists anywhere (an architecture test fails if one appears). Their `reach = all` lets them act across tenants, and every such act is audited naming both tenants.

## Semantics

- **Access implies downward.** A role at a node is the same role at every active descendant, never up or sideways. There are **no deny rules** in v1. The resolver expands this once (`apps/access/resolver.py`); tokens and the sync feed carry the expanded result ([schema/claims-v1.md](schema/claims-v1.md)).
- **Named roles with `can_grant` ceilings.** A role lists the roles its holder may assign and revoke. The catalog is checked at load and by tests: the lists are closed under delegation (nobody can mint a role stronger than their own), platform roles are never tenant-grantable, and **administration does not imply use** (tenant owner and admin carry only identity permissions, no module-use role).
- **Delegated administration stays inside the subtree.** A tenant owner administers their tenant; a site administrator only their site and below. The tenant boundary is hard: a tenant admin cannot see, grant to or reference another tenant's nodes or users, and gets a 404, not a refusal that reveals existence.
- **No self-escalation.** Changing your own grants or membership is always refused, and an authorization failure is reported before any structure check, so the reason cannot be used to probe.
- **Last-holder guards.** The last tenant owner and the last platform administrator cannot be removed or deactivated.

## One policy path, one audit

Every grant, membership, user-lifecycle, tenant and structure change goes through `apps.access.services` (and locations through `apps.locations.services`, which calls it). Nothing else may call the policy-free primitives in accounts and tenancy: an AST test fails the build if it does. Each change writes an `AuditEntry` (actor, actor's tenant, target, node, action, detail, and `cross_tenant` for platform reach) **in the same transaction**; the audit table is append-only (the database refuses update, delete and truncate).

The identity feed does not rely on this discipline alone: database triggers record a feed change for any write that touches identity, whichever code made it ([sync-feed.md](sync-feed.md)).

## Locations

One location model; Agora is the system of record. **A production site is a location type, nothing more** (`kind` is `production_site`, `facility` or `customer_site`). Operating sites (production site, facility) have a 1:1 org node created in the same transaction, which is how grants reach them; customer sites have no node. Downstream associations (gateways, workflow instances, constraints) belong to later tiers and are not on the entity. Rows are archived, never deleted.

Permissions: `platform.sites.manage` creates and retires sites; `locations.manage` at the site's node (or the tenant root for customer locations) edits; `locations.view` reads.

## The console

One HTMX UI, `apps.console`, at two authority scopes (platform, and one tenant). A control the viewer's authority does not allow is **not rendered**; it is not disabled or greyed. A test asserts that no page carries a `disabled` attribute and that a tenant owner's pages lack the platform controls. There is no Django admin.

## Email

Transactional email goes through the outbox only (`apps.outbox`): the policy path enqueues in its own transaction; the `send_outbox` command drains with row locks, backoff and a bounded number of attempts, and scrubs the body after sending. Only `apps.outbox` imports Django's mail module.

## Not in K1 (deferred on purpose)

Licensing or entitlements (owner ruling: billing lives outside the app); TOTP/2FA; a locations machine API and DRF; token introspection; deny rules; pruning of the feed log.
