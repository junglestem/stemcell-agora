# Agora kernel proposal

Session: 01a251a1-433b-7611-8a1b-b13818d12964

This is a planning proposal for the kernel tier of Agora (`junglestem/stemcell-agora`). It is not a ruling. jstem-devops [#53](https://github.com/junglestem/jstem-devops/issues/53) and [#25](https://github.com/junglestem/jstem-devops/issues/25) win wherever this document disagrees with them. Items under [Flagged, not decided](#flagged-not-decided) are readings this proposal refuses to close.

The kernel is the skinny product: central identity, org-tree RBAC, the CRM location registry, and the notification substrate. Formulation, production, orders, and the ZEN + SpiffWorkflow engine are a later tier gated on [#52](https://github.com/junglestem/jstem-devops/issues/52). This document plans the boundary those apps will call. It does not plan the engine.

Work log: [docs/worklog/01a251a1-433b-7611-8a1b-b13818d12964.md](../worklog/01a251a1-433b-7611-8a1b-b13818d12964.md).

## Bound rulings

Taken as given. Implementation does not reopen them.

| Ruling | Source |
| --- | --- |
| Kernel first. A core-only Agora must ship standalone so a partial stack (Moab-only is the named case) still gets central identity. | #53, central-identity comment |
| Django is the identity provider. No Keycloak, no Authentik, no other bundled IdP. | #53 and #25, "Django stack confirmed" |
| Suite apps (Moab, Canopy, Agora) are OIDC clients. Roles are defined centrally and enforced in each app from token claims. | #53, #25 |
| Identity may run as its own small hosted instance. That cost is a pricing concern, not a technical objection. | #53, #25 |
| The skinny app has enough UI for CRM and per-site RBAC. It is not an auth-only service. | #53, #25 |
| Org tree: a corporate parent and site children. Locations are data, not per-site deployments. Eagle Bridges has two plants. | #53 |
| Access = user × org node × module. A corporate grant implies the same access at every child site. | #53, downward-implication refinement |
| Notification subscriptions are opt-in per site. Access inherits. Notifications do not. Subscriptions resolve by location + role. | #53, #25 |
| Two admin layers. jungleSTEM manages tenants, trees, the role catalog, and module definitions. A tenant admin assigns catalog roles to that tenant's users across that tenant's subtree, with no jungleSTEM ticket per assignment. | #53, delegated-RBAC comment |
| Hard tenant boundary. Assign, don't invent. No self-escalation. No grant of platform-administration rights. Same inheritance semantics. Every assignment change is logged with who made it. Tenant-admin UI ships in the skinny core, not later. | #53 |
| CRM is not a sales CRM. It holds client site facts for shipping and for gateway binding, and it is what later drives orders to external invoicing. | #53, plus the product definition in `docs/index.md` |
| One location model. A production site is a constrained type of CRM location. Agora is the system of record. Canopy consumes locations for gateway binding. | #53, integration comment |
| Canopy is one central instance. Sites are bound into it as data. Tag↔SKU lives in Canopy. Agora holds intent; Canopy holds observation. Moab reads both. | #53 |
| Order entry lives in Agora. The remaining external order-flow seam is outbound invoicing. This narrows #52's "ingest from an external ordering platform" step. | #53, order-building comment. #52's issue body was not edited. |
| Modular monolith, HTMX-first, Postgres, UTC stored and viewer-local displayed. A module is present only by a literal `INSTALLED_APPS` entry. Cross-app calls go through `apps.<app>.services`. DRF only for a named consumer. | This repo: `docs/index.md`, `AGENTS.md`, `config/test_arch12_registration.py`, `.importlinter` |
| App chrome is an always-visible icon bar to the left of the profile, fixed order Agora, Moab, Canopy, Bazaar. Adopted apps come from the deployment suite registry (`/.well-known/stemcell-suite.json`). This replaces the dropdown / waffle launcher described in the #25 issue body. | #53, icon-bar comment (later than #25's menu comments) |
| Original Canopy is a dead, read-only reference. Where it and current doctrine differ, doctrine wins. | #53 |
| The workflow engine is not part of this tier. #52 is open. Workflow alerts, when that tier exists, emit into Canopy; Grafana contact points deliver. The workflow product does not grow its own notifier. | #52 |
| Inventory / RFID, MRP, batch costing, and compliance artifacts (SDS, GHS, VOC) are out of the kernel. | #53 issue body |

#25's original open questions (shared identity vs federation, and build-vs-bundle IdP) were closed by the later #53 / #25 comments: one Django identity provider, not federation, not a bundled IdP. Cross-app logout and the provisioning model were not closed. They stay flagged below.

## Recommendations

These are choices among real alternatives. A reviewer can reject any row without reopening a ruling.

| # | Topic | Recommendation |
| --- | --- | --- |
| R1 | Where the kernel code lives | Inside `apps.core`, which `.importlinter` already treats as the shared leaf. Do not add `apps.identity` / `apps.locations` / `apps.notifications` as Django apps. The four concerns always install together, and `apps.core` is forbidden from importing any other local app. Split internal packages under `apps/core/` (`identity`, `org`, `notifications`) with one public `apps.core.services`. |
| R2 | What other apps may import | At the first kernel implementation, narrow the import-linter ignore `apps.** -> apps.core.**` so application code reaches the kernel only through `apps.core.services`. Keep a specific exception only if `{% load core_tags %}` or an equivalent existing helper actually requires one. |
| R3 | Org tree and CRM location | One `OrgNode` table is the location. A second Location table would split the two plants into an RBAC node and a CRM row, which is the drift the "one location model" ruling already closed for production sites. |
| R4 | Tree shape in v1 | Enforce two levels. Exactly one `corporate` root per tenant. Every site's parent is that root. No grandchildren. A parent pointer that silently allows regions would widen "implied downward" and "opt-in per site" without a ruling. |
| R5 | Production site | A boolean on a site node, default false, illegal on the corporate root. No extra production columns until a ruling names the constraints. The node's UUID is the gateway-binding key Canopy stores. |
| R6 | OIDC library | `django-oauth-toolkit` (OIDC provider mode, authorization code + PKCE, RS256). It already targets Django 5.2 and documents RP-initiated logout. Authlib-as-a-server would leave more of the protocol in our code. Keycloak and Authentik are ruled out, not alternatives. |
| R7 | Django admin | Do not install `django.contrib.admin`. Skinny UI is HTMX. Do install `django.contrib.auth`, `sessions`, and `messages` in the same change as the custom user model. |
| R8 | User model | Custom user, UUID primary key, email as the unique login. Set `AUTH_USER_MODEL` before the first identity migration. The scaffold left auth uninstalled for this reason. |
| R9 | Platform admin | A boolean on the user, not a catalog role. Set only by the bootstrap command or by another platform admin. Absent from client-app tokens, so jungleSTEM staff do not become a hidden superuser inside Moab or Canopy. Work inside a tenant is a normal, audited assignment. Do not use Django `is_superuser` for authorization. |
| R10 | Role catalog v1 | Two grantable roles, ranked `member` < `tenant_admin`. Seeded by data migration, not invented in the tenant UI. Modules seeded the same way: `agora.access`, `agora.locations`, `moab`, `canopy`. Later module codes (`agora.formulation`, `agora.production`, `agora.orders`, `agora.inventory`) wait until that tier is real. |
| R11 | Admin does not imply use | A `tenant_admin` grant on `agora.access` confers assignment authority only. Module use is a separate `member` grant. A plant admin who staffs users is not automatically a Moab user. |
| R12 | Delegation | Actor and subject must both be members of the node's tenant. The actor must hold `tenant_admin` at that node or at its corporate ancestor. The actor may grant `member` or `tenant_admin`, and may not grant anything the catalog marks non-grantable. A site-level tenant admin cannot assign on the sibling site or on the corporate node. Allow-only: no per-site deny that punches a hole in a corporate grant. |
| R13 | Claims | The access token carries effective grants for one tenant, already expanded to child sites, as `node_id` + `module` + `role` triples. Client apps match strings. They do not reimplement inheritance. Addresses stay out of the token; clients that need them call the location read. Access tokens live for minutes, not days. The number of minutes is flagged, not picked. |
| R14 | Tenant in the token | One tenant per token. If a user has two memberships, login asks which tenant. A one-tenant deployment never shows the picker. |
| R15 | Notification delivery | The kernel stores opt-ins and resolves recipients. It does not send mail, SMS, or chat, and it does not provision Grafana. #52's "no notifier of our own" and #51's "Canopy generates contact points" stay intact. |
| R16 | Who opts in | The signed-in user opts in or out for themselves, per site. A tenant admin can see the rows and cannot create them for someone else. |
| R17 | Stale opt-in | A subscription with no remaining effective access does not resolve. The row may stay so a later re-grant does not silently re-arm it: resolution requires both the row and the access. Re-arming requires a fresh opt-in. |
| R18 | Named HTTP APIs | DRF, added when the first of these ships and not before. Two reads, both bearer-protected by the OIDC access token: locations (consumers: Canopy, Moab) and resolved subscribers (consumer: Canopy). No general REST surface. OIDC discovery and the suite well-known document are ordinary Django views, not DRF. |
| R19 | Invites without a mailer | v1 has no SMTP. A tenant admin creates the user and sets an initial password out of band. This is a known poor experience. Building a mailer to avoid it would violate R15. |
| R20 | Skinny deployable | One Render web service and one Postgres, the service already stubbed in `render.yaml`. That service is the "small hosted identity instance". Do not split an IdP process away from the CRM UI. |
| R21 | Tenancy vs topology | The schema is multi-tenant from the first migration (a tenant boundary bolted on later touches every row). The first Eagle Bridges deploy is one tenant on its own instance, which matches the working assumption already written in `render.yaml`. That assumption is still marked "not decided" in the stub. This proposal does not decide host topology. |
| R22 | Engine packaging gate | Do not add formulation, production, orders, or workflow apps to `apps/` until ARCH-12 is amended for named product profiles. Today's test requires every on-disk local app to be installed. A runtime flag that omits them is forbidden. See [Skinny packaging](#skinny-packaging). |
| R23 | Identifiers across databases | UUID primary keys. Canopy and Moab store the org-node UUID. They do not share Agora's sequences. |
| R24 | Audit | Append-only assignment events in Postgres (who, whom, node, module, role, grant or revoke, when). Tenant admins read their tenant. Platform admins read all. No update, no delete. This is not the electronic batch record. |
| R25 | Site retirement | Nodes are retired (`retired_at`), not deleted. Canopy may already hold the binding id. |
| R26 | Later Agora apps and foreign keys | Inside this database, a later app may name `core.OrgNode` or `core.User` with a string foreign key and must not import `apps.core.models`. Canopy and Moab, being other databases, hold UUIDs only and read through the named APIs. |

## Flagged, not decided

Implementation stops at the edge of these. It does not pick a quiet default and move on.

1. **Org node vs location, if R3 is rejected.** The rulings name an org tree and a CRM registry as separate concerns, and they never say "one table". R3 is the unification this proposal prefers. The other legal reading is a 1:1 foreign key from each site node to a Location row, with production-site-ness stored only on Location, and a service invariant that keeps them from drifting.

2. **What "module" means in user × node × module.** The access sentence's examples are product areas (orders, production/operations, inventory). The token sentence's examples are suite apps (Moab, Canopy, the batch app). R10 seeds both kinds of code and does not claim the ruling defined one grain.

3. **What "level" means in "no self-escalation".** The rulings require a ceiling and do not define the ladder. R10's two-rung ladder is a proposal. Viewer / editor / approver, or per-module admin ranks, would be a new ruling.

4. **Whether a tenant admin may add a site.** Platform administration "creates and manages the org trees". Delegated administration, as written, is assignment authority. The skinny UI must also cover "the CRM piece", which could be read as creating locations. Recommended reading, still flagged: platform admin creates and retires nodes; tenant admin edits ship-to facts and assignments on nodes that already exist.

5. **Depth past two levels.** "At least one parent and multiple children" fixes a minimum, not a maximum. R4 takes the minimum. A region layer needs an explicit ruling because implication and opt-in both change.

6. **Notification channel.** "Channels can be subscribed per site/role combination" does not say whether a channel is email, a Grafana contact point, an in-app row, or a free-form label. The kernel can store a short channel code once a ruling names the set. Until then the subscription row has a channel field and no seeded codes, and no UI pretends email works.

7. **Delivery direction between Agora and Canopy.** #52 says the workflow product emits events into Canopy and Grafana delivers. #51 says Canopy generates contact points from its own registry and admins author those in Canopy. #53 says Agora resolves recipients by location + role. Those fit together only if Agora is the authority for *who* and Canopy/Grafana is the authority for *how it is sent*. Nobody has ruled whether Canopy pulls `subscribers(...)` or Agora pushes a projection. The kernel ships the pull function either way. It does not build the push.

8. **Moab-only delivery.** A Moab-only deploy has nowhere to put Grafana (#51 bundles Grafana with Canopy, not with the suite). The kernel still stores that deployment's opt-ins so a later Canopy adoption does not start from zero. How Moab notifies a person before Canopy exists is unruled. R15 forbids inventing SMTP to fill the gap.

9. **Corporate-level subscriptions.** Opt-in is specified for child sites. A subscription whose node is the corporate root is not specified. Recommended reading: subscriptions attach to site nodes only.

10. **Cross-app logout.** #25 still lists session and logout semantics as open. django-oauth-toolkit documents RP-initiated logout. Back-channel logout, front-channel logout, and "one logout drops Moab and Canopy together" are not ruled, and this proposal does not assume the library covers them.

11. **Suite-registry authority.** The icon bar reads `/.well-known/stemcell-suite.json`, and each app is supposed to serve that document. For one tenant per instance, a platform-admin adoption list on the tenant and a static deploy-time document are the same fact. The moment one Agora host serves two tenants, one well-known URL cannot vary by tenant. Do not build a per-request registry until topology (R21) is decided. Serve one document per instance.

12. **Canopy's own "locations".** #51 (Dec 6) includes locations in Canopy's twin registry and says everything else reads from Canopy. #53 (Dec 7) makes Agora the system of record and Canopy a consumer for gateway binding. The later ruling wins. This proposal's seam is: Canopy stores Agora's org-node UUID on the gateway binding and does not own the postal address. Canopy's phase-2 registry shape is Canopy's plan to reconcile, not this repo's to invent.

13. **Production-site constraints beyond the boolean.** "Additional constraints" are unnamed. R5 keeps a boolean so the type exists. Columns for scales, printers, COAs, or traceability wait on the requirements discovery #53 already called the critical path.

14. **Invoicing identifiers.** Outbound invoicing is a later order-tier seam. The kernel location holds postal ship-to facts only. Customer account numbers in the accounting system are not kernel fields unless a later ruling puts them there.

15. **Moab's local roles.** #53 names Moab's owner / operator / anonymous, and per-user preferences, as a migration onto central identity. The mapping is Moab's work. `anonymous` is not obviously a user. This proposal does not mint catalog codes named `owner` or `operator`.

16. **Access-token lifetime.** "Minutes, not days" is the recommendation. The number is an operational choice.

17. **Password reset and invite delivery.** With no mailer (R19), a locked-out user is recovered by a tenant admin or a platform admin setting a new password. Whether that is acceptable in production is an owner decision.

18. **Global unique email.** One user row, one email, many memberships, supports jungleSTEM staff who review a tenant and a person who might someday belong to two tenants. It also means two tenants cannot each have a different human at the same address. The alternative is a user row per tenant, which breaks one-login SSO for anyone who does cross tenants. Not ruled either way. R8 + R14 take the global-user reading.

19. **#52's ingest sentence vs #53's order-entry ruling.** Kernel work touches neither. The engine tier, when it is planned, should treat in-app order entry plus an outbound invoicing seam as the later ruling, and should treat #52's external-ingest step as superseded unless #52 is updated to say otherwise.

20. **Original Canopy's schema.** Not mined for this proposal. It is evidence, and doctrine already wins. A later implementation that copies its tables needs a fresh comparison, not a citation of this document.

## Component breakdown

Four components, one Django app (`apps.core`), one public service module. `apps.core` stays a leaf: it imports no other local app.

### Chrome, already present

`/healthz` stays anonymous and keeps touching the database. Base layout, theme, and UTC-to-viewer-local display stay as they are. The icon bar is added to that chrome from the instance's adoption list. Bazaar's slot is the greyed market-tent link until a tenant has adopted it. PRISM stays off the bar.

### Identity provider

Custom user, session login for Agora's own HTMX, and an OIDC provider for Moab and Canopy. Agora's screens use the Django session. Other apps use authorization code with PKCE. No resource-owner password grant. No implicit flow in the clients we register.

Platform-admin bootstrap is a management command that refuses to run twice. Email comes from the environment. The password is typed or passed in the environment for that run and is never written into the repo or the blueprint.

OIDC clients (Moab, Canopy, and later Bazaar) are rows created by a platform admin, with a generated secret shown once. Adding a client is not a code deploy. Client secrets follow the repo rule: env or vault, never git.

### Org tree and locations

Platform-admin screens create the tenant, the corporate root, and the site children, mark the production-site boolean, and retire a node. Tenant-admin screens edit ship-to facts on sites they administer. Corporate nodes do not require a postal address. Site nodes do, because shipping and gateway binding are the point of the registry.

There is no accounts-receivable data, no contact pipeline, and no order document in this component. Orders, when they exist, read the ship-to through `apps.core.services`.

### RBAC

The catalog (modules and roles) is platform data. Assignments are tenant data. The tenant-admin screen lists only that tenant's users and nodes, offers only grantable roles, and writes an audit row in the same transaction as the assignment change. A tenant admin cannot open another tenant, cannot add a module or a role, and cannot set the platform-admin boolean.

Inheritance is implemented once, in `apps.core.services`. Checks, claim generation, and notification resolution all call it. Views do not walk the tree themselves.

### Notification substrate

Opt-in rows and a resolver. That is the whole component. No worker, no template mailer, no Grafana HTTP client, no MQTT.

### Named reads

Thin DRF views that call the service functions and do not contain rules. Canopy uses the location read for gateway binding. Moab uses the same read because #53 says Moab reads locations. Canopy uses the subscriber read when it builds delivery. Moab is not a consumer of the subscriber read until someone rules that it is.

### Outside the kernel

Formulation library, batch scaling, production runs, QC, the electronic batch record, in-app order entry, the outbound invoicing adapter, ZEN, SpiffWorkflow, inventory, RFID, tag↔SKU, twin state, Grafana provisioning, and the collector. Also outside: rewriting Moab's or Canopy's login. Those repos become OIDC clients after this kernel is up. Their cutover checklists live in their repos.

## Data model sketch

UUID primary keys. Timestamps in UTC. No soft-delete except `retired_at` on nodes. String names below are the model sketch, not a migration.

**User.** `id`, `email` (unique, used as the login), `password`, `is_active`, `is_platform_admin`. No per-app passwords.

**Tenant.** `id`, `name`, `slug`.

**Membership.** `user`, `tenant`, unique together. Membership is not a grant. It is what makes the user visible inside the tenant boundary.

**Module.** `code` (unique), `name`. Platform-owned catalog.

**Role.** `code` (unique), `name`, `rank` (integer), `grantable_by_tenant` (bool). Seed: `member` rank 1 grantable, `tenant_admin` rank 2 grantable.

**OrgNode.** `id`, `tenant`, `parent` (null only on the corporate root), `kind` (`corporate` or `site`), `production_site` (bool), `name`, postal fields (`address_lines`, `locality`, `region`, `postal_code`, `country`), `retired_at`. Checks: one corporate root per tenant; a site's parent is that root; `production_site` is false when `kind` is corporate; a site that is not retired has a country and a postal code.

**Assignment.** `user`, `node`, `module`, `role`, `granted_by`, `created_at`. Unique on `(user, node, module, role)`. The node's tenant and the user's membership must match. Grants on a retired node are inert.

**AssignmentEvent.** `actor`, `subject`, `node`, `module`, `role`, `action` (`grant` or `revoke`), `at`. Inserted in the same transaction as the assignment write. No update API.

**NotificationSubscription.** `user`, `node` (a site), `module`, `role`, `channel` (short code; no seeded values until flag 6 is ruled), unique on those five. No parent pointer. No trigger that copies a corporate row onto sites.

**OidcClient.** Whatever django-oauth-toolkit stores for an application (client id, hashed secret, redirect URIs, authorization-code + PKCE). Platform-admin UI over those rows. No hand-built token tables.

**Adoption**, only if flag 11 is implemented as tenant data rather than a static file. `tenant`, `app` (`agora`, `moab`, `canopy`, `bazaar`), unique together. The well-known document for a one-tenant instance is the view of this list. Bazaar can be absent. PRISM cannot be present.

### Service surface other code may call

All of these live in `apps.core.services`. Names are the contract; signatures can move until the first caller exists.

| Function | Behavior |
| --- | --- |
| `effective_grants(user, tenant)` | Direct assignments in that tenant, plus corporate assignments copied onto each non-retired child site. Union. No denies. |
| `has_access(user, node, module, role)` | True when the effective grants contain that triple or a same-module role of equal or higher rank. |
| `assign` / `revoke` | The R12 checks. Writes the assignment and the audit row together. Rejects cross-tenant ids even if the caller knows the UUID. |
| `claims_for(user, tenant)` | `sub`, `email`, `tenant_id`, and the expanded triples. Omits `is_platform_admin`. |
| `update_site_facts` | Postal edits. Platform admin, or a tenant admin with `tenant_admin` at that site or its corporate root. |
| `location(node_id)` | The site-of-record payload: id, tenant, kind, production-site bit, name, postal fields, retired flag. |
| `subscribe` / `unsubscribe` | The signed-in user only, site nodes only. |
| `subscribers(node, module, role, channel)` | Users with a matching opt-in row who also `has_access` for that triple. Empty when the channel set is still unruled and the caller passes an unknown code. |

HTMX views and the two DRF views call these. They do not re-query past them to apply a second, quieter rule.

### Claim sketch

```
sub: <user uuid>
email: <email>
tenant_id: <tenant uuid>
grants: [
  { "node_id": "<uuid>", "module": "moab", "role": "member" },
  { "node_id": "<site uuid>", "module": "moab", "role": "member" }
]
```

The first triple in that example is a direct corporate grant. The second is the same grant implied onto a child. Both are present so a corporate screen and a site screen can match without walking parents. `grants` is the authorization fact. It is not the location record.

## Access rules the tests will have to pin

These are the cases that make inheritance and delegation either real or accidental. They belong in the kernel test suite when this is built. They are listed here so the rules are reviewable before code.

- A corporate `member` grant on `moab` authorizes both sites. It does not authorize `canopy`.
- The same grant does not create a notification subscription at either site.
- A subscription at site A does not notify for site B, even when access at B is implied.
- A subscription at site A does not resolve after the underlying grant is revoked, until the user opts in again.
- A tenant admin at site A who assigns on site B, on the corporate node, or in another tenant, is rejected and writes no audit row (the attempt is not an assignment change).
- A tenant admin cannot grant `tenant_admin` at the corporate node when they hold it only at a site.
- A tenant admin cannot create a module, a role, or a platform admin.
- An `operator`-shaped need is met with `member` until Moab's migration ruling says otherwise. No third role appears in v1 by default.
- Two grants at one node union. A site `tenant_admin` plus an implied corporate `member` is a tenant admin at that site, and a member by implication, and the ceiling follows the higher rank.
- A retired site drops out of `effective_grants` and out of `subscribers`. The UUID remains resolvable by `location` so Canopy can see that the binding is retired.

## Notification and Canopy boundary

```
Agora kernel                         Canopy (later, their repo)
--------------                       -------------------------
who has access                       gateway bound to org-node UUID
who opted in at which site           tag <-> SKU, twin state
location postal facts                Grafana contact points, alert delivery
        |                                      ^
        |  location read, subscriber read      |
        +--------------------------------------+
```

The workflow tier, after #52, emits events into Canopy. It asks `apps.core.services` who is allowed to act on a location and, if it needs a recipient list, it asks `subscribers`. It does not import OIDC models and it does not open an SMTP connection.

#51's "admins work only in Canopy's registry" covers Grafana, MQTT, and twin configuration, which Canopy generates. It does not move CRM addresses or suite RBAC back into Canopy. Those are the Dec 7 rulings.

## Engine boundary

When a future plan adds the engine, it may depend on the kernel in only these ways:

- Call `apps.core.services` for access, claims input, locations, and subscribers.
- Store org-node and user UUIDs, or string-reference the kernel models, without importing `apps.core` except `services` (and whatever templatetag exception R2 records).
- Treat order documents, invoicing adapters, formulation versions, and workflow instances as its own tables.
- Emit alert events outward. Do not add a notifier beside the kernel's resolver.

The kernel does not gain a workflow hook, a signal bus, or a ZEN evaluation stub "so the engine has somewhere to plug in". A service function the engine can call is the plug.

#52 remains the gate. Nothing in the kernel build sequence imports SpiffWorkflow or ZEN, and nothing in it chooses an answer for #52's spike list (editor embedding, LGPL packaging, BPMN coverage, persistence).

## Skinny packaging

### What "standalone" means

The skinny product is this repo, deployed as one web process and one Postgres, with local apps limited to `apps.core`. Moab and Canopy are separate deployments that trust this process's issuer URL. A Moab-only client runs Agora-kernel + Moab and does not run Canopy, formulation, production, or orders.

That is the same shape as the current `render.yaml` stub (web + Postgres + env group, no module flags, no workers). Making the stub real is a deploy task: issuer URL, a generated `DJANGO_SECRET_KEY`, the first platform admin, and OIDC client secrets in the consumers' secret stores. This proposal does not edit the stub. The stub's own header still owns plan size, region, and topology.

`DJANGO_SETTINGS_MODULE` continues to point at `config.settings`, whose `INSTALLED_APPS` is a literal list. Third-party entries added with the kernel (`django.contrib.auth`, `sessions`, `messages`, `oauth2_provider`, and `rest_framework` only once a named read exists) are literal too. There is no `KERNEL_ONLY` setting.

### Why a second settings flag is not the packaging plan

`config/test_arch12_registration.py` fails the build if any directory under `apps/` with an `apps.py` is missing from `INSTALLED_APPS`, and it fails the build if local apps are added or removed conditionally. So:

- Today, skinny is automatic. The only local app is `apps.core`.
- The day `apps/formulation/` exists on disk, every honest settings module must install it, and the "standalone kernel" is gone.
- Hiding later apps behind an environment flag is the pattern ARCH-12 was written to forbid.

Before the first non-kernel app is added, amend ARCH-12 so a **product profile** is a named settings module with its own literal `INSTALLED_APPS`, and disk parity becomes: every on-disk app belongs to at least one profile, and each profile's list is exactly its declared apps. The full profile is a superset of the kernel profile. CI runs both. Render selects a profile with `DJANGO_SETTINGS_MODULE`, which is Django's own entry point, not a flag inside one module. That amendment is a gate on the engine tier. It is not kernel work, and it is not a license to weaken the "no conditional local apps" rule.

Two repos (kernel repo vs product repo) would also satisfy the test and would break the modular-monolith ruling. Not recommended.

### Footprint

One new runtime dependency for the issuer: `django-oauth-toolkit`, pinned the same way Django is pinned, and justified because the alternative is hand-written OIDC. `djangorestframework` waits until the first named read. No Redis, no Celery, no mail library, no IdP container.

## Build sequence

Each step is a deployable main branch on its own. Earlier steps stay up if a later step slips. None of them require #52.

**K1. Login.** Custom user, auth, sessions, messages, HTMX login and logout, one-shot platform-admin bootstrap. `/healthz` stays open. Ships when an operator can sign in to Agora and nobody else can. Does not yet log Moab in.

**K2. Tenants and locations.** Tenant, two-level org node, postal facts, production-site boolean, retire. Platform-admin screens can create Eagle Bridges, the corporate root, and the two plants. Ships when those rows exist and a non-platform user still cannot see them. No public location API yet, so an unbound read is not sitting on the internet waiting for OIDC.

**K3. Suite chrome.** Icon bar and `/.well-known/stemcell-suite.json` from the instance adoption list (flag 11's one-instance reading). Ships when the four slots render in the ruled order, the current app is marked, and an unadopted app is the junglestem.com link. Independent of OIDC. Depends on K2 only because adoption is stored per tenant.

**K4. Issuer.** django-oauth-toolkit, discovery, JWKS, authorization code + PKCE, RS256, platform-admin client registration, RP-initiated logout for the Agora session side. Claims are `sub`, `email`, and `tenant_id`, with `grants` empty or absent until K5. Ships when a single test client, or Moab if Moab is ready, completes a login and receives an ID token. This is the first slice a partial stack can point at. Access enforcement in Moab stays Moab's local problem until K5's claims are real; do not pretend empty grants are RBAC.

**K5. RBAC.** Catalog seed, assignments, the R12 checks, audit, tenant-admin screens, `claims_for` expanded. Ships when the access-rule list above passes and a tenant admin can staff both plants without a platform admin in the loop. This is the delegated-administration milestone the skinny product exists for.

**K6. Opt-in.** Subscription rows and `subscribers`, HTMX for the signed-in user, site picker limited to sites they can see. Ships when opt-in does not follow a corporate grant and a revoked user disappears from `subscribers`. Nothing is sent.

**K7. Named reads.** DRF location read (Canopy, Moab) and subscriber read (Canopy), bearer token, grants checked. Ships when Canopy's future binding work can resolve a location UUID to postal facts and a production-site bit, and gets a 403 for a token whose tenant does not own the node.

**K8. Deploy notes, still not a silent blueprint edit.** Turn up the skinny service from the existing stub shape, record the issuer URL, and hand Moab and Canopy their client credentials through their own secret stores. Cutover of Moab's user table is a Moab change. This step is done when a Moab-only staging tenant logs in through Agora and Agora's tenant admin, not Django admin, is how that tenant's users are assigned.

K3 can land any time after K2. K6 can land in parallel with K7's location read once K5 is in. K7's subscriber read waits on K6.

## Risks

- **Revocation lag.** A tenant admin's revoke is real in Agora immediately and real in Moab only when the access token dies. Long-lived tokens make the audit log a fiction. Short tokens plus refresh are the mitigation. Back-channel revocation is flag 10, not a silent extra.
- **ARCH-12 surprise.** The first person to add `apps/orders` without the profile amendment makes the skinny deploy impossible under the current test, or tempts them to delete the test. R22 is the mitigation.
- **Two location systems.** If Canopy phase 2 ships a location master before K7, the Dec 7 system-of-record ruling is already broken. The mitigation is the seam in flag 12, agreed with Canopy before that phase, not a second model in Agora.
- **Protocol dependency.** django-oauth-toolkit becomes security-critical. Pin it, let the existing pip-audit and gitleaks gates cover it, and do not wrap it in a second OIDC stack "just in case".
- **Out-of-band passwords.** R19 will be abused or scribbled on paper. Accepted until an owner rules on mail. Do not "temporarily" log the initial password.
- **Inheritance implemented twice.** Once in `effective_grants` and again, slightly differently, in a view or in Moab. The claim expansion exists so Moab never walks the tree. If Moab starts walking parent ids from a raw grant list, the two will drift.
- **Platform-admin boolean as a back door.** If a client token ever includes it, every suite app inherits a superuser. R9 keeps it out of `claims_for`. A test should pin that absence.
- **Unique email collisions** across tenants (flag 18).
- **Scope creep into the engine.** A kernel PR that vendors SpiffWorkflow, adds a webhook receiver for orders, or generates Grafana dashboards is outside this plan and outside the rulings' sequence.

## What implementation must not do

- Must not treat this file as a ruling that overrides #53 or #25.
- Must not install Keycloak, Authentik, or Django admin.
- Must not feature-flag local apps.
- Must not send notifications, provision Grafana, or add a mailer as part of "completing" the substrate.
- Must not import ZEN or SpiffWorkflow.
- Must not mine original Canopy as a template. Compare it as evidence, and where it differs, follow the doctrine in this repo and the rulings above.
- Must not fill a flagged item with a default inside a migration. A flagged item that blocks a step blocks the step until it is ruled or this proposal is explicitly amended.

## Sources

- jstem-devops #53, issue body and every comment through the icon-bar ruling (2026-12-07).
- jstem-devops #25, issue body and every comment through the Canopy terminology ruling (2026-12-07). The build-vs-bundle question in the 13:28 UTC comment is closed by the "Django stack confirmed" comment the same day.
- jstem-devops #52, issue body only (no comments). Used for the engine and notifier boundary, not as a kernel design.
- jstem-devops #51, issue body and the comments on zero manual tokens, one central Canopy, and the Canopy terminology split. Used for the location system-of-record tension and for Grafana as the delivery runtime.
- This repo: `docs/index.md`, `AGENTS.md`, `README.md`, `config/settings.py`, `config/test_arch12_registration.py`, `.importlinter`, `render.yaml`, `apps/core/services.py`.
