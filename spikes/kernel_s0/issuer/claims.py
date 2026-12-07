"""Inheritance expansion + the claims document. ONE builder feeds both the ID token/userinfo and the sync feed,
so the online path and the offline (cache) path cannot disagree about who may do what."""
from collections import defaultdict

from .catalog import ROLES, module_of
from .models import Grant, OrgNode


def expand_grants(direct, children):
    """Pure. `direct`: iterable of (node_id, role). `children`: {node_id: [child_id, ...]}.

    A grant of `role` at a node implies the same role at every descendant, and nowhere else: never up, never sideways.
    Returns {role: sorted [node_id, ...]} with duplicates (same role reached by two paths) collapsed."""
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


class ClaimsBuilder:
    """Loads the (tiny) tree and all grants once; builds claims for any number of users for one audience module."""

    def __init__(self, module):
        self.module = module
        self.children = defaultdict(list)
        for node_id, parent_id in OrgNode.objects.values_list("id", "parent_id"):
            if parent_id:
                self.children[str(parent_id)].append(str(node_id))
        self.direct = defaultdict(list)
        for user_id, node_id, role in Grant.objects.values_list("user_id", "node_id", "role"):
            self.direct[str(user_id)].append((str(node_id), role))

    def grants_for(self, user):
        mine = [(n, r) for n, r in self.direct.get(str(user.pk), []) if r in ROLES and module_of(r) == self.module]
        return expand_grants(mine, self.children)

    def build(self, user):
        return {"sub": str(user.pk), "email": user.email, "name": user.name, "grants": self.grants_for(user)}


def claims_for(user, module):
    return ClaimsBuilder(module).build(user)
