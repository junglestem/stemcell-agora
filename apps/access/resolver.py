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
