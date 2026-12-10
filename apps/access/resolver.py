"""Inheritance expansion: from stored direct grants to effective grants.

Access implies downward: a grant of a role at a node is the same role at every active descendant, and nowhere else, never up
and never sideways. There are no deny rules in v1. The IdP expands this into token claims and the sync feed so client apps
only ever match strings (`node in grants[role]`) and never traverse the tree.
"""
from collections import defaultdict

from apps.accounts import services as accounts
from apps.tenancy import services as tenancy

from . import catalog as cat
from .models import Grant


def expand(direct, children) -> dict:
    """Pure. `direct`: iterable of (node_id, role). `children`: {node_id: [child_id, ...]} over ACTIVE nodes only.

    Returns {role: sorted [node_id, ...]}; the same role reached by two paths collapses to one entry."""
    out = defaultdict(set)
    for node_id, role in direct:
        stack = [node_id]
        while stack:
            n = stack.pop()
            if n in out[role]:
                continue
            out[role].add(n)
            stack.extend(children.get(n, ()))
    return {role: sorted(nodes) for role, nodes in sorted(out.items())}


class Resolver:
    """Loads the (tiny) tree, memberships and grants once, then answers for any number of users.

    A direct grant counts only while its node, its tenant and the holder's membership in that tenant are all active, and only
    if the catalog still defines the role. `roles` limits the answer (an audience module's roles); None = every catalog role."""

    def __init__(self, roles=None):
        catalog = cat.load()
        self.roles = frozenset(catalog.roles) if roles is None else frozenset(roles) & frozenset(catalog.roles)
        self.node_tenant, self.children = {}, defaultdict(list)
        for node_id, parent_id, tenant_id in tenancy.active_graph():
            self.node_tenant[node_id] = tenant_id
            if parent_id:
                self.children[parent_id].append(node_id)
        self.members = set(accounts.active_memberships())
        self.direct = defaultdict(list)
        for user_id, node_id, role in Grant.objects.filter(role__in=self.roles).values_list("user_id", "node_id", "role"):
            tenant_id = self.node_tenant.get(node_id)
            if tenant_id is not None and (user_id, tenant_id) in self.members:
                self.direct[user_id].append((node_id, role))

    def grants_for(self, user_id) -> dict:
        """{role: [node id strings]} (effective, expanded) for one user, JSON-ready."""
        expanded = expand(self.direct.get(user_id, ()), self.children)
        return {role: sorted(str(n) for n in nodes) for role, nodes in expanded.items()}

    def users_with(self, role: str, node_id) -> set:
        """User ids holding `role` effectively at `node_id`: a direct grant at the node or at any ancestor."""
        ancestors, current = set(), node_id
        parent_of = {c: p for p, kids in self.children.items() for c in kids}
        while current is not None and current not in ancestors:
            ancestors.add(current)
            current = parent_of.get(current)
        return {u for u, rows in self.direct.items() if any(r == role and n in ancestors for n, r in rows)}


class AccessResolver(Resolver):
    """The tier and the rights of any number of users, from the kernel's own roles (the `agora` module), loaded once.

    `rights` is what the claims carry to the client apps: {verb: [node id, ...]} for view, update, create and delete, each the nodes at
    which the user's effective permissions include the matching `data.*` permission. It is computed exactly as `Authority.permissions_at`
    computes it (the one policy), but for every node at once: the permissions of the roles held at or above the node (inheritance
    expanded, so a corporate grant reaches every active site below it), plus the tenant-wide read a held role confers (`tenant_read`),
    and a client-side account is cut down to read whatever a stored grant says. A `right_*` override therefore shows up here like any role.

    `tier` is the highest of the six held (the tenant ladder, or the client ladder for a client-side account), or None."""

    def __init__(self):
        super().__init__(cat.load().roles_of_module(cat.KERNEL_MODULE))
        self._catalog = cat.load()
        self.tenant_nodes = defaultdict(set)
        for node_id, tenant_id in self.node_tenant.items():
            self.tenant_nodes[tenant_id].add(node_id)

    def access_for(self, user_id) -> tuple[str | None, dict]:
        """(tier, {verb: sorted [node id strings]}) for one user; (None, {}) when they hold no kernel grant that counts."""
        direct = self.direct.get(user_id, ())
        if not direct:
            return None, {}
        roles = self._catalog.roles
        held = {role for _node, role in direct}
        is_client = any(roles[r].side == cat.CLIENT_SIDE for r in held)
        tier = next((key.split(".", 1)[1] for key in (cat.CLIENT_TIERS if is_client else cat.TENANT_TIERS) if key in held), None)
        permissions = defaultdict(set)  # node id -> the permissions held there
        for role, nodes in expand(direct, self.children).items():
            for node_id in nodes:
                permissions[node_id] |= roles[role].permissions
        if not is_client:  # a client-side account has no tenant-wide read (and is read-only anyway)
            tenant_read = defaultdict(set)
            for node_id, role in direct:
                tenant_read[self.node_tenant[node_id]] |= roles[role].tenant_read
            for tenant_id, perms in tenant_read.items():
                for node_id in self.tenant_nodes[tenant_id]:
                    permissions[node_id] |= perms
        allowed = cat.CLIENT_PERMISSIONS if is_client else None
        rights = {
            verb: sorted(str(n) for n, perms in permissions.items() if permission in perms and (allowed is None or permission in allowed))
            for verb, permission in cat.VERBS.items()
        }
        return tier, rights
