"""Access's seam: the SINGLE POLICY PATH for every change to who may do what, plus the reads the rest of Agora needs.

Every assignment (grant, revoke, membership, user deactivation) runs through one set of checks and writes one append-only audit
entry in the same transaction:

  * hard tenant boundary: authority is looked up from the actor's own grants on the target node and its ancestors, in the
    node's own tenant, so a grant means nothing in another tenant. Nothing crosses a tenant: there is no layer above the tenant
    owner (issue #21), and no cross-tenant act exists to audit;
  * ceilings: the roles an actor may assign are the union of `can_grant` of the roles they hold at or above that node (central
    catalog only; a tenant cannot invent roles or modules);
  * no self-escalation: nobody changes their own grants, ever;
  * last owner: the last tenant owner cannot be removed or deactivated by anyone;
  * the target must be an active member of the node's tenant;
  * account lifecycle follows the hierarchy: a tenant owner may deactivate and reactivate an account whose authority sits entirely
    inside their tenant. Deactivation is never deletion: the identity stays as the audit anchor.

There are no deny rules, and no boolean on the user: authority is ordinary grants.

The only writes made without an actor are deploy-time, from the command line, where there is no one to authorize them: the
provisioning of the tenant and its first owner (`bootstrap_tenant`) and the one-off repair of a sole tenant that the original
platform-layer migration retired (`restore_sole_tenant`, issue #32).
"""
from dataclasses import dataclass, field

from django.db import transaction
from django.utils.text import slugify

from apps.accounts import services as accounts
from apps.tenancy import services as tenancy

from . import catalog as cat
from .models import AuditEntry, Grant
from .resolver import Resolver, expand  # noqa: F401  (re-exported: the claims builder and the engine surface use them)

OrgNode, Tenant = tenancy.OrgNode, tenancy.Tenant  # type names only; the model classes belong to tenancy


class PolicyDenied(Exception):
    """A change was refused by policy. `code` is stable (tests and the UI branch on it); `message` is safe to show."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# --- authority ------------------------------------------------------------------------------------------------------------
class Authority:
    """What one actor may do, computed from the database at construction (build one per request or per operation)."""

    def __init__(self, actor):
        self.actor = actor
        self.catalog = cat.load()
        self.local: list[tuple[OrgNode, cat.Role]] = []
        if actor is None or not actor.is_active:
            return
        tenant_ids = set(accounts.active_tenant_ids(actor))
        grants = Grant.objects.filter(user=actor, node__is_active=True, node__tenant_id__in=tenant_ids).select_related("node__tenant", "node__parent")
        for grant in grants:
            role = self.catalog.role(grant.role)
            if role is not None:
                self.local.append((grant.node, role))

    def roles_at(self, node: OrgNode) -> set:
        """Roles held at or above the node, inside its own tenant."""
        chain = {n.pk for n in tenancy.ancestors_and_self(node)}
        return {role for gnode, role in self.local if gnode.tenant_id == node.tenant_id and gnode.pk in chain}

    def permissions_at(self, node: OrgNode) -> frozenset:
        return frozenset(p for r in self.roles_at(node) for p in r.permissions)

    def has_permission(self, node: OrgNode, permission: str) -> bool:
        return permission in self.permissions_at(node)

    def can_assign(self, node: OrgNode, role_key: str) -> bool:
        """May the actor assign (and so revoke) `role_key` at `node`: the ceiling of the roles they hold at or above it."""
        return any(role_key in r.can_grant for r in self.roles_at(node))

    def grantable_roles(self, node: OrgNode) -> list[cat.Role]:
        """Roles the actor may assign at this node (ceiling and placement both satisfied), for the UI to offer. A role outside
        this list is not rendered at all."""
        ceiling = frozenset(k for r in self.roles_at(node) for k in r.can_grant)
        out = []
        for key in sorted(ceiling):
            role = self.catalog.role(key)
            if role is not None and _placement_problem(node, role) is None:
                out.append(role)
        return out


def _placement_problem(node: OrgNode, role: cat.Role) -> tuple[str, str] | None:
    if role.placement == cat.CORPORATE_ONLY and node.parent_id is not None:
        return "placement", f"{role.label} can only be granted at the corporate node."
    return None


def _need_active_actor(actor):
    if actor is None or not actor.is_active:
        raise PolicyDenied("inactive_actor", "Your account is not active.")


def authority(actor) -> Authority:
    return Authority(actor)


# --- audit ----------------------------------------------------------------------------------------------------------------
def record_audit(action, *, actor=None, target=None, tenant=None, node=None, role="", before=None, after=None, detail=None) -> AuditEntry:
    """Append one audit entry. Call inside the transaction that makes the change. Public so other modules (locations) write
    their own entries to the same trail; nothing else writes this table."""
    module = ""
    if role and cat.load().role(role):
        module = cat.load().role(role).module
    return AuditEntry.objects.create(
        action=action, actor=actor, actor_email=getattr(actor, "email", "") or "",
        target_user=target, target_email=getattr(target, "email", "") or "",
        tenant=tenant, actor_tenant=tenant, node=node, role=role, module=module,
        before=before, after=after, detail=detail or {},
    )


# --- guards ---------------------------------------------------------------------------------------------------------------
def _active_holders(role: str, node: OrgNode) -> list:
    return list(
        Grant.objects.filter(role=role, node=node, user__is_active=True, user__memberships__tenant_id=node.tenant_id, user__memberships__is_active=True)
        .values_list("user_id", flat=True)
        .distinct()
    )


def _last_owner_guard(target, node: OrgNode, role_key: str):
    """The last tenant owner cannot be removed or deactivated by anyone: add another owner first."""
    if role_key == cat.TENANT_OWNER and _active_holders(role_key, node) == [target.pk]:
        raise PolicyDenied("last_owner", "That is the last owner of this tenant; add another owner before removing this one.")


# --- grants ---------------------------------------------------------------------------------------------------------------
@transaction.atomic
def grant_role(actor, target, node: OrgNode, role_key: str) -> Grant:
    """Assign `role_key` at `node` to `target`. The one place a grant is created."""
    _need_active_actor(actor)
    node = tenancy.get_node(node.pk) if node is not None else None
    if node is None:
        raise PolicyDenied("unknown_node", "That node does not exist.")
    if actor.pk == target.pk:
        raise PolicyDenied("self_change", "You cannot change your own access.")
    role = cat.load().role(role_key)
    if role is None:
        raise PolicyDenied("unknown_role", "That role is not in the catalog.")
    # Authorization comes first: an actor with no authority here learns nothing about the node, the target or the role's placement
    # from the answer (no probing whether a user is a member of another tenant, for instance).
    if not Authority(actor).can_assign(node, role_key):
        raise PolicyDenied("ceiling", "You may not assign that role here.")
    if not node.is_active or not node.tenant.is_active:
        raise PolicyDenied("retired", "That site or tenant is retired.")
    problem = _placement_problem(node, role)
    if problem:
        raise PolicyDenied(*problem)
    if not target.is_active:
        raise PolicyDenied("inactive_target", "That user is deactivated.")
    if not accounts.has_active_membership(target, node.tenant):
        raise PolicyDenied("not_member", "That person is not a member of this tenant.")
    existing = Grant.objects.filter(user=target, node=node, role=role_key).first()
    if existing is not None:
        return existing  # idempotent: no change, no audit row
    grant = Grant.objects.create(user=target, node=node, role=role_key, granted_by=actor)
    record_audit(
        "grant.add", actor=actor, target=target, tenant=node.tenant, node=node, role=role_key,
        before=None, after={"user": str(target.pk), "node": str(node.pk), "role": role_key},
    )
    return grant


@transaction.atomic
def revoke_role(actor, target, node: OrgNode, role_key: str, *, _via_membership_end=False) -> bool:
    """Remove `role_key` at `node` from `target`. Authority to revoke is the same ceiling as authority to grant."""
    _need_active_actor(actor)
    node = tenancy.get_node(node.pk)
    if node is None:
        raise PolicyDenied("unknown_node", "That node does not exist.")
    if actor.pk == target.pk:
        raise PolicyDenied("self_change", "You cannot change your own access.")
    if not Authority(actor).can_assign(node, role_key):
        raise PolicyDenied("ceiling", "You may not remove that role here.")
    grant = Grant.objects.filter(user=target, node=node, role=role_key).first()
    if grant is None:
        return False
    _last_owner_guard(target, node, role_key)
    before = {"user": str(target.pk), "node": str(node.pk), "role": role_key}
    grant.delete()
    record_audit(
        "grant.revoke", actor=actor, target=target, tenant=node.tenant, node=node, role=role_key,
        before=before, after=None, detail={"via": "membership.end"} if _via_membership_end else {},
    )
    return True


# --- membership and users ---------------------------------------------------------------------------------------------------
@dataclass
class InviteResult:
    """Deliberately says nothing about whether the address already had an account elsewhere (uniform invite responses)."""
    email: str
    message: str = "If that address can be invited, they will receive an email."
    notes: list = field(default_factory=list)


@transaction.atomic
def invite_member(actor, tenant: Tenant, email: str, name: str) -> InviteResult:
    """Add a person to the tenant (creating their account if needed) and email them. No grants: access is a separate, audited step."""
    _need_active_actor(actor)
    tenant = tenancy.get_tenant(id=tenant.pk)
    if tenant is None or not tenant.is_active:
        raise PolicyDenied("retired", "That tenant is retired.")
    root = tenancy.root_of(tenant)
    if not Authority(actor).has_permission(root, "identity.invite"):
        raise PolicyDenied("no_permission", "You may not invite people to this tenant.")
    try:
        email = accounts.normalize_email(email)
    except accounts.AccountsError as exc:
        raise PolicyDenied("invalid", str(exc)) from exc
    user = accounts.get_by_email(email)
    created = user is None
    if created:
        try:
            user = accounts.create_user(email, name)
        except accounts.AccountsError as exc:
            raise PolicyDenied("invalid", str(exc)) from exc
        record_audit("user.create", actor=actor, target=user, tenant=tenant, after={"user": str(user.pk)})
    prior = accounts.get_membership(user, tenant)
    newly_member = prior is None or not prior.is_active
    if newly_member:
        accounts.add_membership(user, tenant)
        record_audit("membership.add", actor=actor, target=user, tenant=tenant, before={"active": False} if prior else None, after={"active": True})
        if user.is_active:
            if created or not user.has_usable_password():
                accounts.send_invite_email(user, tenant.name, getattr(actor, "name", ""))
            else:
                accounts.send_added_notice(user, tenant.name)
    return InviteResult(email=email)


@transaction.atomic
def end_membership(actor, tenant: Tenant, user) -> bool:
    """End a user's membership in the tenant and remove their grants there (so re-adding never resurrects old access).
    The actor must be allowed to revoke every one of those grants; they cannot use this to strip an owner they could not revoke."""
    _need_active_actor(actor)
    tenant = tenancy.get_tenant(id=tenant.pk)
    if tenant is None:
        raise PolicyDenied("unknown_tenant", "That tenant does not exist.")
    if actor.pk == user.pk:
        raise PolicyDenied("self_change", "You cannot remove your own membership.")
    root = tenancy.root_of(tenant)
    auth = Authority(actor)
    if not auth.has_permission(root, "identity.members.end"):
        raise PolicyDenied("no_permission", "You may not remove people from this tenant.")
    if not accounts.has_active_membership(user, tenant):
        return False
    grants = list(Grant.objects.filter(user=user, node__tenant=tenant).select_related("node__tenant", "node__parent"))
    for g in grants:
        if not auth.can_assign(g.node, g.role):
            raise PolicyDenied("ceiling", "This person holds access you are not allowed to remove, so you cannot remove them.")
    for g in grants:
        revoke_role(actor, user, g.node, g.role, _via_membership_end=True)
    accounts.end_membership(user, tenant)
    record_audit("membership.end", actor=actor, target=user, tenant=tenant, before={"active": True}, after={"active": False})
    return True


def _managing_tenant(actor, user) -> Tenant:
    """The one tenant in which `actor` may manage `user`'s account, or PolicyDenied.

    Account lifecycle follows the hierarchy: the actor must hold `identity.accounts.manage` at the corporate node of a tenant the
    user is an active member of, and the user's authority must sit ENTIRELY inside that tenant (no active membership and no grant
    anywhere else). An account that reaches beyond one tenant is not any single tenant owner's to deactivate."""
    auth = Authority(actor)
    member_of = {m.tenant_id for m in accounts.memberships_of(user) if m.is_active}
    tenant = None
    for tenant_id in {node.tenant_id for node, _role in auth.local} & member_of:
        candidate = tenancy.get_tenant(id=tenant_id)
        if auth.has_permission(tenancy.root_of(candidate), "identity.accounts.manage"):
            tenant = candidate
            break
    if tenant is None:
        raise PolicyDenied("no_permission", "You may not manage that account.")
    if member_of != {tenant.pk} or Grant.objects.filter(user=user).exclude(node__tenant=tenant).exists():
        raise PolicyDenied("outside_tenant", "That account has access outside your tenant, so you cannot manage it.")
    for g in Grant.objects.filter(user=user, node__tenant=tenant).select_related("node__parent", "node__tenant"):
        if not auth.can_assign(g.node, g.role):
            raise PolicyDenied("ceiling", "This person holds access you are not allowed to remove, so you cannot manage their account.")
    return tenant


def can_manage_account(actor, user) -> bool:
    """Would `set_user_active` / `rename_user` accept this actor for this account (scope only)? For the UI to decide whether to render the controls."""
    if actor is None or not actor.is_active:
        return False
    try:
        _managing_tenant(actor, user)
    except PolicyDenied:
        return False
    return True


@transaction.atomic
def set_user_active(actor, user, active: bool) -> bool:
    """Deactivate (or reactivate) an account: a tenant owner, for an account whose authority sits entirely inside their tenant.
    Never self, never the last owner, never a deletion (the identity stays as the audit anchor). Deactivation revokes the user's
    tokens through accounts' signal (the issuer listens)."""
    _need_active_actor(actor)
    if actor.pk == user.pk:
        raise PolicyDenied("self_change", "You cannot change your own account state.")
    tenant = _managing_tenant(actor, user)
    if user.is_active == active:
        return False
    if not active:
        _last_owner_guard(user, tenancy.root_of(tenant), cat.TENANT_OWNER)
    accounts.set_active(user, active)
    record_audit("user.deactivate" if not active else "user.reactivate", actor=actor, target=user, tenant=tenant,
                 before={"is_active": not active}, after={"is_active": active})
    return True


@transaction.atomic
def rename_user(actor, user, name: str):
    """Pseudonymize or correct a display name (ruling 6): the same authority as deactivation; the id and every record link stay."""
    _need_active_actor(actor)
    tenant = _managing_tenant(actor, user)
    before = user.name
    try:
        accounts.rename(user, name)
    except accounts.AccountsError as exc:
        raise PolicyDenied("invalid", str(exc)) from exc
    record_audit("user.rename", actor=actor, target=user, tenant=tenant, before={"name": before}, after={"name": user.name})
    return user


# --- structure -----------------------------------------------------------------------------------------------------------------
def require_permission(actor, permission: str, node: OrgNode) -> None:
    """Authorize a non-grant operation (used by locations); raises PolicyDenied."""
    _need_active_actor(actor)
    if not Authority(actor).has_permission(node, permission):
        raise PolicyDenied("no_permission", "You may not do that here.")


# --- reads for the console and the engine surface ------------------------------------------------------------------------------
def grants_in_tenant(actor, tenant: Tenant) -> list[Grant]:
    """Direct grants in the tenant that the actor may see: only at nodes where they hold identity.view (their own subtree and below)."""
    auth = Authority(actor)
    out = []
    for g in Grant.objects.filter(node__tenant=tenant).select_related("user", "node__parent", "node__tenant").order_by("user__name", "node__name", "role"):
        if "identity.view" in auth.permissions_at(g.node):
            out.append(g)
    return out


def grants_of_user(actor, user, tenant: Tenant) -> list[Grant]:
    return [g for g in grants_in_tenant(actor, tenant) if g.user_id == user.pk]


def tenant_permissions(actor, tenant: Tenant) -> frozenset:
    """Permissions the actor holds at the tenant's corporate node (tenant-level actions: invite, end membership)."""
    return Authority(actor).permissions_at(tenancy.root_of(tenant))


def permissions_anywhere(actor, tenant: Tenant) -> frozenset:
    """Every permission the actor holds at any node of the tenant: decides which console sections exist for them (a site-scoped
    administrator has identity.view at their site, not at the corporate node)."""
    auth = Authority(actor)
    perms = set()
    for node in tenancy.nodes_of(tenant):
        perms |= auth.permissions_at(node)
    return frozenset(perms)


def use_nodes(actor, tenant: Tenant) -> list[OrgNode]:
    """Nodes of the tenant the actor may USE: where they hold a role that is not identity-class, and every active node below
    (access implies downward). Administration does not imply use, so an owner or administrator with no use role gets none."""
    auth = Authority(actor)
    seen: dict = {}
    for node, role in auth.local:
        if node.tenant_id == tenant.pk and not role.identity_class:
            seen.update({n.pk: n for n in tenancy.descendants_and_self(node) if n.is_active})
    return list(seen.values())


def visible_tenants(actor) -> list[Tenant]:
    """Tenants the actor may open in the console: those where they hold a grant carrying identity.view or locations.view."""
    auth = Authority(actor)
    seen, out = set(), []
    for node, role in auth.local:
        if node.tenant_id not in seen and role.permissions & {"identity.view", "locations.view"}:
            seen.add(node.tenant_id)
            out.append(node.tenant)
    return sorted(out, key=lambda t: t.name)


def audit_entries(actor, tenant: Tenant, limit: int = 100) -> list[AuditEntry]:
    """A tenant's audit trail, for an actor holding identity.view at its corporate node. There is no all-tenants trail."""
    if not Authority(actor).has_permission(tenancy.root_of(tenant), "identity.view"):
        raise PolicyDenied("no_permission", "You may not read this tenant's audit trail.")
    qs = AuditEntry.objects.select_related("actor", "target_user", "tenant", "node")
    return list(qs.filter(tenant=tenant)[:limit])


def effective_grants(user, module: str) -> dict:
    """{role: [node ids]} for one user and one audience module (inheritance expanded)."""
    if not user.is_active:
        return {}
    return Resolver(cat.load().roles_of_module(module)).grants_for(user.pk)


def grant_resolver(module: str) -> Resolver:
    """A resolver for an audience module's roles: the claims builder and the sync feed share it, so token claims and the cache cannot disagree."""
    return Resolver(cat.load().roles_of_module(module))


def users_with(role: str, node: OrgNode) -> list:
    """Engine surface (report §1): active users who hold `role` effectively at `node`."""
    ids = Resolver([role]).users_with(role, node.pk)
    return [u for u in accounts.users_by_ids(ids).values() if u.is_active]


def audiences() -> frozenset:
    return cat.load().audiences


def role_label(key: str) -> str:
    role = cat.load().role(key)
    return role.label if role else key


# --- provisioning (deploy time, from the command line; no actor) -----------------------------------------------------------------
@transaction.atomic
def provision_tenant(name: str, slug: str, owner_email: str, owner_name: str, password: str) -> tuple:
    """Create a tenant, its corporate node and its first owner (an ordinary user holding an ordinary tenant_owner grant), writing one
    audit entry. This is the one grant made without an actor (there is no one to authorize it). It is never reachable from the
    web UI or any service: only the `bootstrap_tenant` command calls it (an architecture test enforces that)."""
    try:
        tenant, root = tenancy.create_tenant(name, slug)
        owner_email = accounts.normalize_email(owner_email)
        if accounts.get_by_email(owner_email) is not None:
            raise PolicyDenied("invalid", "An account with that email already exists.")
        user = accounts.create_user(owner_email, owner_name, password)
    except (tenancy.TenancyError, accounts.AccountsError) as exc:
        raise PolicyDenied("invalid", str(exc)) from exc
    accounts.add_membership(user, tenant)
    Grant.objects.create(user=user, node=root, role=cat.TENANT_OWNER, granted_by=None)
    record_audit("bootstrap.tenant", actor=None, target=user, tenant=tenant, node=root, role=cat.TENANT_OWNER,
                 after={"tenant": str(tenant.pk), "slug": tenant.slug, "user": str(user.pk)}, detail={"via": "command line"})
    return tenant, user


def bootstrap_tenant(name: str, slug: str, owner_email: str, owner_name: str, password: str) -> tuple:
    """Deploy-time provisioning of an instance's tenant and first owner. One suite instance serves one client, so this runs once
    and refuses if any tenant exists."""
    if tenancy.list_tenants():
        raise PolicyDenied("already_bootstrapped", "A tenant already exists; bootstrap runs once.")
    return provision_tenant(name, slug, owner_email, owner_name, password)


# --- restoring a sole tenant that the original access.0003 retired (issue #32; deploy time, from the command line; no actor) -------
RESTORE_DETAIL = {"via": "management command", "issue": "stemcell-agora#32", "reason": "restoring a sole tenant retired by access.0003"}
# Grants written by the ORIGINAL access.0003 (stemcell-agora#21) carry these keys in their audit rows. The catalog no longer defines them,
# so the mapping is spelled out here: the first administrator becomes the tenant owner (as `provision_tenant` makes one); support staff
# get nothing back.
_LEGACY_OWNER_ROLE, _LEGACY_SUPPORT_ROLE = "agora.platform_admin", "agora.platform_support"


@dataclass
class RestoreReport:
    tenant: Tenant
    changes: list = field(default_factory=list)  # what was done, one line each
    skipped: list = field(default_factory=list)  # what could not be restored, and why


def _retirement_entries(tenant: Tenant, action: str):
    """The audit rows the original access.0003 wrote for `tenant`: the only signature that it, not a person, retired it."""
    return AuditEntry.objects.filter(tenant=tenant, action=action, detail__via="migration", detail__issue="stemcell-agora#21").order_by("id")


def _restore_audit(action, report: RestoreReport, *, user=None, node=None, role="", before=None, after=None):
    return record_audit(action, actor=None, target=user, tenant=report.tenant, node=node, role=role, before=before, after=after, detail=dict(RESTORE_DETAIL))


def _replacement_slug(tenant: Tenant) -> str:
    """A slug that replaces the reserved word. The name when it slugifies to something other than empty or `platform`;
    otherwise the tenant id, which is stable and never that word."""
    slug = slugify(tenant.name or "")[:40]
    if slug and slug != "platform":
        return slug
    return slugify(str(tenant.pk))[:40]


def _set_slug(report: RestoreReport, root: OrgNode, explicit: str) -> None:
    """Apply an operator slug, or replace a reserved one. An unusable explicit slug is reported and does not win: the
    reserved slug is still replaced from the name, or from the tenant id when the name slugifies to nothing or `platform`."""
    tenant, note, target = report.tenant, "", ""
    if explicit:
        target = slugify(explicit)[:40]
        if not target or target == "platform":
            note = "slug: 'platform' is the reserved name being replaced" if target == "platform" else "slug: the requested slug is empty"
            target = ""
    if not target and tenant.slug == "platform":
        target = _replacement_slug(tenant)
        if not note and target == slugify(str(tenant.pk))[:40]:
            note = "slug: the name does not yield a usable slug; using the tenant id"
    if note:
        report.skipped.append(note)
    if not target or target == tenant.slug:
        return
    old = tenant.slug
    try:
        tenancy.set_tenant_slug(tenant, target)
    except tenancy.TenancyError as exc:
        raise PolicyDenied("invalid", str(exc)) from exc
    _restore_audit("tenant.convert", report, node=root, before={"slug": old}, after={"slug": tenant.slug})
    report.changes.append(f"slug {old!r} -> {tenant.slug!r}")


def _replay_retirement(report: RestoreReport, root: OrgNode, slug: str) -> None:
    """Undo, from its own audit rows, what the original access.0003 did to this tenant: reactivate it and its root, end the
    retirement of the memberships it ended, and re-make the grants it revoked (the removed roles mapped as described above)."""
    tenant = report.tenant
    tenancy.set_tenant_active(tenant, True)
    _restore_audit("tenant.restore", report, node=root, before={"is_active": False}, after={"is_active": True})
    report.changes.append("tenant and corporate node reactivated")
    _set_slug(report, root, slug)

    for entry in _retirement_entries(tenant, "membership.end"):
        user = entry.target_user
        membership = accounts.get_membership(user, tenant) if user else None
        if membership is not None and not membership.is_active:
            accounts.add_membership(user, tenant)
            _restore_audit("membership.restore", report, user=user, before={"active": False}, after={"active": True})
            report.changes.append(f"membership restored: {user.email}")

    for entry in _retirement_entries(tenant, "grant.revoke"):
        was = entry.before or {}
        role_key = {_LEGACY_OWNER_ROLE: cat.TENANT_OWNER, _LEGACY_SUPPORT_ROLE: None}.get(was.get("role"), was.get("role"))
        user, node = accounts.get_user(was.get("user")), tenancy.get_node(was.get("node"))
        label = f"{was.get('role')} for {entry.target_email}"
        if role_key is None:
            report.skipped.append(f"{label}: platform support has no equivalent and is not restored")
            continue
        role = cat.load().role(role_key)
        if user is None or node is None or node.tenant_id != tenant.pk or role is None:
            report.skipped.append(f"{label}: the user, node or role no longer exists")
            continue
        if role_key == cat.TENANT_OWNER:
            node = root
        if _placement_problem(node, role) or not accounts.has_active_membership(user, tenant):
            report.skipped.append(f"{label}: not placeable here, or the user is not an active member")
            continue
        if Grant.objects.filter(user=user, node=node, role=role_key).exists():
            continue
        Grant.objects.create(user=user, node=node, role=role_key, granted_by=None)
        _restore_audit("grant.add", report, user=user, node=node, role=role_key, before=None, after={"user": str(user.pk), "node": str(node.pk), "role": role_key})
        report.changes.append(f"grant restored: {role_key} for {user.email}" + (f" (was {was['role']})" if role_key != was.get("role") else ""))


def _ensure_owner(report: RestoreReport, root: OrgNode, owner_email: str) -> None:
    """Name the tenant's owner when the record names none. Refused when the tenant already has one: this is repair of an ownerless
    instance, not a second way to hand out authority outside the policy path."""
    user = accounts.get_by_email(owner_email)
    if user is None or not user.is_active or not accounts.has_active_membership(user, report.tenant):
        raise PolicyDenied("not_member", "That address is not an active member of the tenant.")
    holders = _active_holders(cat.TENANT_OWNER, root)
    if user.pk in holders:
        return
    if holders:
        raise PolicyDenied("owner_exists", "The tenant already has an owner; add owners in the app.")
    Grant.objects.create(user=user, node=root, role=cat.TENANT_OWNER, granted_by=None)
    _restore_audit("grant.add", report, user=user, node=root, role=cat.TENANT_OWNER, before=None,
                   after={"user": str(user.pk), "node": str(root.pk), "role": cat.TENANT_OWNER})
    report.changes.append(f"owner named: {user.email}")


@transaction.atomic
def restore_sole_tenant(*, slug: str = "", owner_email: str = "") -> RestoreReport:
    """Repair an instance whose ONLY tenant was retired by the original access.0003 (stemcell-agora#32): reactivate it, restore the
    memberships and grants that migration removed (the first administrator becomes the tenant owner), and give a reserved slug a
    proper one. Idempotent: on a tenant that is already active it changes nothing, and neither override is applied (so re-running
    never undoes a later, deliberate revoke, and never renames or assigns an owner on a tenant the migration did not retire), and that
    includes a run that lost a race to a concurrent repair: the tenant row is locked before its state is read. An
    instance converted by the corrected migration needs no repair. All or nothing, one actor-less audit row per change. Refuses
    unless the tenant is the instance's only one, and unless the record shows the migration (not a person) retired it. Both
    overrides run only after that check. Fails, rolling back, if the tenant would be left without an owner: pass `owner_email`
    to name one."""
    tenants = tenancy.list_tenants()
    if len(tenants) != 1:
        raise PolicyDenied("not_sole_tenant", "This repair is for an instance with exactly one tenant.")
    # Lock the row, then decide. Two runs that read the tenant as inactive before either wrote would both replay the retirement
    # (a second rename over the first, a doubled audit trail). The lock serialises them and the loser re-reads the winner's commit.
    tenant = tenancy.lock_tenant(tenants[0].pk)
    report = RestoreReport(tenant)
    # Already active: this is not the retired tenant the command repairs. Return before either override so an ordinary
    # sole tenant cannot be renamed, and a member cannot be minted into an owner, with no retirement record.
    if tenant.is_active:
        return report
    if not _retirement_entries(tenant, "tenant.retire").exists():
        raise PolicyDenied("retired_deliberately", "The tenant was not retired by the platform-layer migration; it is not restored from here.")
    root = tenancy.root_of(tenant)
    _replay_retirement(report, root, slug)
    if owner_email:
        _ensure_owner(report, root, owner_email)
    if not _active_holders(cat.TENANT_OWNER, root):
        raise PolicyDenied("no_owner", "No owner could be restored: the record shows no first administrator. Name one with --owner-email.")
    return report
