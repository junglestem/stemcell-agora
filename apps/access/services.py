"""Access's seam: the SINGLE POLICY PATH for every change to who may do what, plus the reads the rest of Agora needs.

Every assignment (grant, revoke, membership, tenant creation, user deactivation) runs through one set of checks and writes one
append-only audit entry in the same transaction:

  * hard tenant boundary: authority is looked up from the actor's own grants on the target node and its ancestors, in the
    node's own tenant, so a tenant administrator's grants mean nothing in another tenant (only platform *reach* crosses, and
    then the audit row names both tenants);
  * ceilings: the roles an actor may assign are the union of `can_grant` of the roles they hold at or above that node (central
    catalog only; a tenant cannot invent roles or modules);
  * no self-escalation: nobody changes their own grants, ever; platform powers are never tenant-grantable (catalog scope);
  * last owner: the last tenant owner cannot be removed by tenant authority, the last platform administrator by anyone;
  * the target must be an active member of the node's tenant.

There are no deny rules. Platform authority is ordinary grants inside the reserved platform tenant: there is no boolean on the user.
"""
from dataclasses import dataclass, field

from django.db import transaction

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
        self.platform_roles: set[cat.Role] = set()
        if actor is None or not actor.is_active:
            return
        tenant_ids = set(accounts.active_tenant_ids(actor))
        grants = Grant.objects.filter(user=actor, node__is_active=True, node__tenant_id__in=tenant_ids).select_related("node__tenant", "node__parent")
        for grant in grants:
            role = self.catalog.role(grant.role)
            if role is None:
                continue
            self.local.append((grant.node, role))
            if role.reach_all and grant.node.tenant.is_platform and grant.node.parent_id is None:
                self.platform_roles.add(role)

    def _local_roles_at(self, node: OrgNode) -> set:
        chain = {n.pk for n in tenancy.ancestors_and_self(node)}
        return {role for gnode, role in self.local if gnode.tenant_id == node.tenant_id and gnode.pk in chain}

    def roles_at(self, node: OrgNode) -> tuple[set, set]:
        """(roles held at or above the node inside its own tenant, roles whose authority reaches it from the platform)."""
        return self._local_roles_at(node), set(self.platform_roles)

    def permissions_at(self, node: OrgNode) -> frozenset:
        local, platform = self.roles_at(node)
        return frozenset(p for r in local | platform for p in r.permissions)

    def ceiling_at(self, node: OrgNode) -> tuple[frozenset, frozenset]:
        local, platform = self.roles_at(node)
        return frozenset(k for r in local for k in r.can_grant), frozenset(k for r in platform for k in r.can_grant)

    def via(self, node: OrgNode, *, permission: str | None = None, role: str | None = None) -> str | None:
        """How the actor is authorized for a permission or for assigning `role` at `node`: "local", "platform", or None."""
        local, platform = self.roles_at(node)
        if permission is not None:
            if any(permission in r.permissions for r in local):
                return "local"
            return "platform" if any(permission in r.permissions for r in platform) else None
        if any(role in r.can_grant for r in local):
            return "local"
        return "platform" if any(role in r.can_grant for r in platform) else None

    @property
    def platform_permissions(self) -> frozenset:
        return frozenset(p for r in self.platform_roles for p in r.permissions)

    def grantable_roles(self, node: OrgNode) -> list[cat.Role]:
        """Roles the actor may assign at this node (ceiling, scope and placement all satisfied), for the UI to offer. A role
        outside this list is not rendered at all."""
        local, platform = self.ceiling_at(node)
        out = []
        for key in sorted(local | platform):
            role = self.catalog.role(key)
            if role is not None and _placement_problem(node, role) is None:
                out.append(role)
        return out


def _placement_problem(node: OrgNode, role: cat.Role) -> tuple[str, str] | None:
    if role.scope == cat.PLATFORM and not node.tenant.is_platform:
        return "wrong_scope", "Platform roles can only be granted inside the platform tenant."
    if role.scope == cat.TENANT and node.tenant.is_platform:
        return "wrong_scope", "The platform tenant holds only platform roles."
    if role.placement == cat.CORPORATE_ONLY and node.parent_id is not None:
        return "placement", f"{role.label} can only be granted at the corporate node."
    return None


def _need_active_actor(actor):
    if actor is None or not actor.is_active:
        raise PolicyDenied("inactive_actor", "Your account is not active.")


def authority(actor) -> Authority:
    return Authority(actor)


# --- audit ----------------------------------------------------------------------------------------------------------------
def record_audit(action, *, actor=None, target=None, tenant=None, node=None, role="", before=None, after=None, detail=None, actor_tenant=None) -> AuditEntry:
    """Append one audit entry. Call inside the transaction that makes the change. Public so other modules (locations) write
    their own entries to the same trail; nothing else writes this table."""
    module = ""
    if role and cat.load().role(role):
        module = cat.load().role(role).module
    return AuditEntry.objects.create(
        action=action, actor=actor, actor_email=getattr(actor, "email", "") or "",
        target_user=target, target_email=getattr(target, "email", "") or "",
        tenant=tenant, actor_tenant=actor_tenant or tenant, node=node, role=role, module=module,
        before=before, after=after, detail=detail or {},
    )


def _actor_tenant(actor, tenant, via):
    """Whose authority was used: the subject tenant for local authority, the platform tenant for platform reach."""
    if via == "platform":
        return tenancy.platform_tenant()
    return tenant


def _audit_detail(via, extra=None):
    d = dict(extra or {})
    if via == "platform":
        d["cross_tenant"] = True
    return d


# --- guards ---------------------------------------------------------------------------------------------------------------
def _active_holders(role: str, node: OrgNode) -> list:
    return list(
        Grant.objects.filter(role=role, node=node, user__is_active=True, user__memberships__tenant_id=node.tenant_id, user__memberships__is_active=True)
        .values_list("user_id", flat=True)
        .distinct()
    )


def _last_holder_guard(actor_authority: Authority, target, node: OrgNode, role_key: str, via: str):
    """The last tenant owner cannot be removed by tenant authority; the last platform administrator by nobody."""
    if role_key == cat.PLATFORM_ADMIN:
        holders = _active_holders(role_key, node)
        if holders == [target.pk]:
            raise PolicyDenied("last_owner", "That is the last platform administrator; add another before removing this one.")
    if role_key == cat.TENANT_OWNER and via == "local":
        holders = _active_holders(role_key, node)
        if holders == [target.pk]:
            raise PolicyDenied("last_owner", "That is the last owner of this tenant. Only platform staff can remove them.")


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
    auth = Authority(actor)
    via = auth.via(node, role=role_key)
    if via is None:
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
        "grant.add", actor=actor, target=target, tenant=node.tenant, actor_tenant=_actor_tenant(actor, node.tenant, via), node=node, role=role_key,
        before=None, after={"user": str(target.pk), "node": str(node.pk), "role": role_key}, detail=_audit_detail(via),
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
    auth = Authority(actor)
    via = auth.via(node, role=role_key)
    if via is None:
        raise PolicyDenied("ceiling", "You may not remove that role here.")
    grant = Grant.objects.filter(user=target, node=node, role=role_key).first()
    if grant is None:
        return False
    _last_holder_guard(auth, target, node, role_key, via)
    before = {"user": str(target.pk), "node": str(node.pk), "role": role_key}
    grant.delete()
    record_audit(
        "grant.revoke", actor=actor, target=target, tenant=node.tenant, actor_tenant=_actor_tenant(actor, node.tenant, via), node=node, role=role_key,
        before=before, after=None, detail=_audit_detail(via, {"via": "membership.end"} if _via_membership_end else None),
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
    auth = Authority(actor)
    via = auth.via(root, permission="identity.invite")
    if via is None:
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
        record_audit("user.create", actor=actor, target=user, tenant=tenant, actor_tenant=_actor_tenant(actor, tenant, via),
                     after={"user": str(user.pk)}, detail=_audit_detail(via))
    prior = accounts.get_membership(user, tenant)
    newly_member = prior is None or not prior.is_active
    if newly_member:
        accounts.add_membership(user, tenant)
        record_audit("membership.add", actor=actor, target=user, tenant=tenant, actor_tenant=_actor_tenant(actor, tenant, via),
                     before={"active": False} if prior else None, after={"active": True}, detail=_audit_detail(via))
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
    via = auth.via(root, permission="identity.members.end")
    if via is None:
        raise PolicyDenied("no_permission", "You may not remove people from this tenant.")
    if not accounts.has_active_membership(user, tenant):
        return False
    grants = list(Grant.objects.filter(user=user, node__tenant=tenant).select_related("node__tenant", "node__parent"))
    for g in grants:
        if auth.via(g.node, role=g.role) is None:
            raise PolicyDenied("ceiling", "This person holds access you are not allowed to remove, so you cannot remove them.")
    for g in grants:
        revoke_role(actor, user, g.node, g.role, _via_membership_end=True)
    accounts.end_membership(user, tenant)
    record_audit("membership.end", actor=actor, target=user, tenant=tenant, actor_tenant=_actor_tenant(actor, tenant, via),
                 before={"active": True}, after={"active": False}, detail=_audit_detail(via))
    return True


@transaction.atomic
def set_user_active(actor, user, active: bool) -> bool:
    """Deactivate (or reactivate) the account itself: platform authority only, never self, and never the last platform administrator.
    Deactivation revokes the user's tokens through accounts' signal (the issuer listens)."""
    _need_active_actor(actor)
    if actor.pk == user.pk:
        raise PolicyDenied("self_change", "You cannot change your own account state.")
    auth = Authority(actor)
    if "platform.users.deactivate" not in auth.platform_permissions:
        raise PolicyDenied("no_permission", "Only platform staff can deactivate or reactivate accounts.")
    if user.is_active == active:
        return False
    platform = tenancy.platform_tenant()
    if not active and platform is not None:
        root = tenancy.root_of(platform)
        if _active_holders(cat.PLATFORM_ADMIN, root) == [user.pk]:
            raise PolicyDenied("last_owner", "That is the last platform administrator.")
    accounts.set_active(user, active)
    record_audit("user.deactivate" if not active else "user.reactivate", actor=actor, target=user, tenant=platform, actor_tenant=platform,
                 before={"is_active": not active}, after={"is_active": active}, detail={"cross_tenant": True})
    return True


@transaction.atomic
def rename_user(actor, user, name: str):
    """Pseudonymize or correct a display name (ruling 6): platform authority; the id and every record link stay."""
    _need_active_actor(actor)
    auth = Authority(actor)
    if "platform.users.deactivate" not in auth.platform_permissions:
        raise PolicyDenied("no_permission", "Only platform staff can rename accounts.")
    before = user.name
    try:
        accounts.rename(user, name)
    except accounts.AccountsError as exc:
        raise PolicyDenied("invalid", str(exc)) from exc
    record_audit("user.rename", actor=actor, target=user, before={"name": before}, after={"name": user.name}, detail={"cross_tenant": True})
    return user


# --- tenants and structure ----------------------------------------------------------------------------------------------------
def require_permission(actor, permission: str, node: OrgNode) -> str:
    """Authorize a non-grant operation (used by locations). Returns "local" or "platform"; raises PolicyDenied."""
    _need_active_actor(actor)
    via = Authority(actor).via(node, permission=permission)
    if via is None:
        raise PolicyDenied("no_permission", "You may not do that here.")
    return via


@transaction.atomic
def create_tenant(actor, name: str, slug: str, owner_email: str, owner_name: str) -> Tenant:
    """Platform authority: a new tenant, its corporate node, and its first owner (invited, then granted tenant_owner)."""
    _need_active_actor(actor)
    auth = Authority(actor)
    if "platform.tenants.manage" not in auth.platform_permissions:
        raise PolicyDenied("no_permission", "Only platform staff can create tenants.")
    try:
        tenant, root = tenancy.create_tenant(name, slug)
    except tenancy.TenancyError as exc:
        raise PolicyDenied("invalid", str(exc)) from exc
    record_audit("tenant.create", actor=actor, tenant=tenant, actor_tenant=tenancy.platform_tenant(), node=root,
                 after={"tenant": str(tenant.pk), "slug": tenant.slug}, detail={"cross_tenant": True})
    invite_member(actor, tenant, owner_email, owner_name)
    owner = accounts.get_by_email(owner_email)
    grant_role(actor, owner, root, cat.TENANT_OWNER)
    return tenant


@transaction.atomic
def set_tenant_active(actor, tenant: Tenant, active: bool) -> Tenant:
    _need_active_actor(actor)
    if "platform.tenants.manage" not in Authority(actor).platform_permissions:
        raise PolicyDenied("no_permission", "Only platform staff can retire or restore tenants.")
    try:
        tenancy.set_tenant_active(tenant, active)
    except tenancy.TenancyError as exc:
        raise PolicyDenied("invalid", str(exc)) from exc
    record_audit("tenant.retire" if not active else "tenant.restore", actor=actor, tenant=tenant, actor_tenant=tenancy.platform_tenant(),
                 before={"is_active": not active}, after={"is_active": active}, detail={"cross_tenant": True})
    return tenant


# --- reads for the console and the engine surface ------------------------------------------------------------------------------
def grants_in_tenant(actor, tenant: Tenant) -> list[Grant]:
    """Direct grants in the tenant that the actor may see: only at nodes where they hold identity.view (their own subtree
    and below, or everything under platform reach)."""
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


def platform_permissions(actor) -> frozenset:
    """What the actor may do with platform reach: empty for anyone without a platform role."""
    return Authority(actor).platform_permissions


def visible_tenants(actor) -> list[Tenant]:
    """Tenants the actor may open in the console: all of them under platform reach, otherwise those where they hold a grant
    carrying identity.view or locations.view."""
    auth = Authority(actor)
    if auth.platform_roles:
        return tenancy.list_tenants()
    seen, out = set(), []
    for node, role in auth.local:
        if node.tenant_id not in seen and role.permissions & {"identity.view", "locations.view"}:
            seen.add(node.tenant_id)
            out.append(node.tenant)
    return sorted(out, key=lambda t: t.name)


def audit_entries(actor, tenant: Tenant | None = None, limit: int = 100) -> list[AuditEntry]:
    """The audit trail the actor may read: a tenant's (identity.view at its corporate node), or all of it (platform.view)."""
    auth = Authority(actor)
    qs = AuditEntry.objects.select_related("actor", "target_user", "tenant", "node")
    if tenant is None:
        if "platform.view" not in auth.platform_permissions:
            raise PolicyDenied("no_permission", "Only platform staff can read the whole audit trail.")
        return list(qs[:limit])
    if "identity.view" not in auth.permissions_at(tenancy.root_of(tenant)):
        raise PolicyDenied("no_permission", "You may not read this tenant's audit trail.")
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


# --- bootstrap (root recovery path: one shot, refuses to run twice) ------------------------------------------------------------
@transaction.atomic
def bootstrap_platform(email: str, name: str, password: str, tenant_name: str = "jungleSTEM") -> tuple:
    """Create the platform tenant and its first platform administrator. This is the one grant made without an actor (there is
    no one to authorize it), run from the command line at provisioning time, and it refuses to run if a platform tenant exists."""
    if tenancy.platform_tenant() is not None:
        raise PolicyDenied("already_bootstrapped", "The platform tenant already exists; bootstrap runs once.")
    tenant, root = tenancy.create_tenant(tenant_name, "platform", is_platform=True)
    user = accounts.create_user(email, name, password)
    accounts.add_membership(user, tenant)
    Grant.objects.create(user=user, node=root, role=cat.PLATFORM_ADMIN, granted_by=None)
    record_audit("bootstrap.platform", actor=None, target=user, tenant=tenant, node=root, role=cat.PLATFORM_ADMIN,
                 after={"user": str(user.pk)}, detail={"via": "command line"})
    return tenant, user
