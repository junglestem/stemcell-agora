"""The role catalog, loaded from `catalog.toml` and validated.

Pure data, no database. The file is the single source of role and module keys; `Grant.role` stores the key as text and the
resolver ignores any stored key the catalog no longer defines (fail closed), so retiring a role is a file change.
"""
import tomllib
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

CATALOG_PATH = Path(__file__).with_name("catalog.toml")

CORPORATE_ONLY, ANYWHERE = "corporate", "any"
# placement -> the node classes (`tenancy.node_class`) the role may be granted on
PLACEMENTS = {
    CORPORATE_ONLY: frozenset({"root"}),
    "tenant_site": frozenset({"tenant_site"}),
    "tenant": frozenset({"root", "tenant_site"}),
    "company": frozenset({"company"}),
    "client_site": frozenset({"client_site"}),
    "client": frozenset({"company", "client_site"}),
    ANYWHERE: frozenset({"root", "company", "tenant_site", "client_site"}),
}
TENANT_SIDE, CLIENT_SIDE = "tenant", "client"

TENANT_OWNER = "agora.tenant_owner"
# Carried by the tenant owner alone (catalog invariant): the permissions nobody below the owner may hold or give.
OWNER_ONLY_PERMISSIONS = frozenset({"config.manage", "config.export", "identity.accounts.manage", "identity.sites.manage"})
CLIENT_PERMISSIONS = frozenset({"data.view"})  # all a client-side account is ever allowed to do (clients are read-only, full stop)
# The tiers, highest first (the claims' `tier` is the highest one held; a tier is the role key without its module prefix). An account is
# tenant-side or client-side, so each side has its own ladder.
TENANT_TIERS = ("agora.tenant_owner", "agora.tenant_admin", "agora.site_manager", "agora.site_user")
CLIENT_TIERS = ("agora.client_manager", "agora.client_site_user")
KERNEL_MODULE = "agora"
# The claims' `rights`: verb -> the business-data permission that decides it.
VERBS = {"view": "data.view", "update": "data.update", "create": "data.create", "delete": "data.delete"}

ALLOWED_FIELDS = {"module", "placement", "identity_class", "label", "permissions", "can_grant", "side", "tenant_read"}


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class Role:
    key: str
    module: str
    placement: str
    identity_class: bool
    label: str
    permissions: frozenset
    can_grant: frozenset
    side: str = ""  # "tenant", "client" or "" (neutral: the client-app roles)
    tenant_read: frozenset = frozenset()  # ".view" permissions conferred tenant-wide wherever the role is held

    @property
    def node_classes(self) -> frozenset:
        return PLACEMENTS[self.placement]


@dataclass(frozen=True)
class Catalog:
    roles: dict  # key -> Role
    modules: dict  # key -> {"label":..., "audience": bool}

    def role(self, key: str) -> Role | None:
        return self.roles.get(key)

    def roles_of_module(self, module: str) -> frozenset:
        return frozenset(k for k, r in self.roles.items() if r.module == module)

    @property
    def audiences(self) -> frozenset:
        return frozenset(k for k, m in self.modules.items() if m["audience"])


def parse(text: str) -> Catalog:
    data = tomllib.loads(text)
    if data.get("version") != 2:
        raise CatalogError("catalog.toml: unsupported version")
    modules = {k: {"label": v["label"], "audience": bool(v["audience"])} for k, v in data.get("modules", {}).items()}
    raw = data.get("roles", {})
    keys = set(raw)
    roles = {}
    for key, body in raw.items():
        module = body["module"]
        if module not in modules or not key.startswith(module + "."):
            raise CatalogError(f"{key}: must be prefixed by its module key and the module must exist")
        if body["placement"] not in PLACEMENTS:
            raise CatalogError(f"{key}: bad placement")
        if body.get("side", "") not in ("", TENANT_SIDE, CLIENT_SIDE):
            raise CatalogError(f"{key}: bad side")
        if set(body) - ALLOWED_FIELDS:
            raise CatalogError(f"{key}: unknown field(s) {sorted(set(body) - ALLOWED_FIELDS)} (there is no scope or reach: authority never crosses a tenant)")
        grants = set()
        for pattern in body.get("can_grant", []):
            matched = {k for k in keys if fnmatchcase(k, pattern)}
            if not matched:
                raise CatalogError(f"{key}: can_grant entry {pattern!r} matches no role")
            grants |= matched
        roles[key] = Role(
            key=key, module=module, placement=body["placement"], identity_class=bool(body.get("identity_class")), label=body["label"],
            permissions=frozenset(body.get("permissions", [])), can_grant=frozenset(grants), side=body.get("side", ""),
            tenant_read=frozenset(body.get("tenant_read", [])),
        )
    catalog = Catalog(roles=roles, modules=modules)
    problems = invariant_problems(catalog)
    if problems:
        raise CatalogError("catalog.toml invariants broken:\n  " + "\n  ".join(problems))
    return catalog


def invariant_problems(catalog: Catalog) -> list[str]:
    """The catalog invariants (see the file header). Returned, not raised, so tests can assert each one individually."""
    problems = []
    vocabulary = frozenset(p for r in catalog.roles.values() for p in r.permissions)
    owner = catalog.roles.get(TENANT_OWNER)
    if owner is None:
        problems.append(f"{TENANT_OWNER} is not defined")
    else:
        if owner.permissions != vocabulary:
            problems.append(f"{TENANT_OWNER} must carry every permission in the vocabulary (global full CRUD, nothing hidden); missing {sorted(vocabulary - owner.permissions)}")
        if owner.placement != CORPORATE_ONLY:
            problems.append(f"{TENANT_OWNER} sits at the root only")
    for tier in TENANT_TIERS + CLIENT_TIERS:
        if tier not in catalog.roles:
            problems.append(f"{tier} is a tier but is not defined")
    for role in catalog.roles.values():
        for granted in role.can_grant:
            if catalog.roles[granted].module in catalog.audiences:
                problems.append(f"{role.key} may grant {granted}: the client-app roles are retired as grantable (the tier and rights claims replaced them)")
            target = catalog.roles[granted]
            if not target.can_grant <= role.can_grant:
                extra = sorted(target.can_grant - role.can_grant)
                problems.append(f"{role.key} may grant {granted}, whose own grant list exceeds its own: {extra}")
            if not target.permissions <= role.permissions:
                extra = sorted(target.permissions - role.permissions)
                problems.append(f"{role.key} may grant {granted}, which carries permissions the granter does not (the envelope rule): {extra}")
            if granted == TENANT_OWNER:
                problems.append(f"{role.key} may grant {TENANT_OWNER}: the owner is single and made only at deploy time")
        if role.key != TENANT_OWNER and role.permissions & OWNER_ONLY_PERMISSIONS:
            problems.append(f"{role.key} carries owner-only permissions: {sorted(role.permissions & OWNER_ONLY_PERMISSIONS)}")
        if role.module in catalog.audiences and (role.permissions or role.tenant_read):
            problems.append(f"{role.key}: client-module roles carry no kernel permissions")
        if role.module in catalog.audiences and role.side:
            problems.append(f"{role.key}: a client-app role is neutral (no side)")
        if not all(p.endswith(".view") for p in role.tenant_read) or not role.tenant_read <= role.permissions:
            problems.append(f"{role.key}: tenant_read is view permissions the role itself carries, and nothing else")
        if role.side == CLIENT_SIDE:
            if not role.permissions <= CLIENT_PERMISSIONS:
                problems.append(f"{role.key}: clients are read-only: a client-side role carries {sorted(CLIENT_PERMISSIONS)} and nothing else")
            if role.tenant_read or role.can_grant or role.identity_class:
                problems.append(f"{role.key}: a client-side role has no tenant-wide read, no can_grant and no administration")
            if not role.node_classes <= {"company", "client_site"}:
                problems.append(f"{role.key}: a client-side role is placed on client nodes only")
        if role.side == TENANT_SIDE and role.node_classes - {"root", "tenant_site"}:
            problems.append(f"{role.key}: a tenant-side role is never placed on a client node")
    return problems


@lru_cache(maxsize=1)
def load() -> Catalog:
    return parse(CATALOG_PATH.read_text())


# Department keys are tenant-owned. The role suffix still comes from this catalog.
DEPARTMENT_TIERS = {
    "view": ("View", {"read"}),
    "collaborator": ("Collaborator", {"read", "create", "update"}),
    "manager": ("Manager", {"read", "create", "update", "delete"}),
}


def department_role(key: str) -> Role | None:
    prefix, _, rest = key.partition(".")
    code, _, tier = rest.partition(".")
    if prefix != "department" or not code or tier not in DEPARTMENT_TIERS:
        return None
    label, verbs = DEPARTMENT_TIERS[tier]
    return Role(key, "department", "tenant", False, label, frozenset(verbs), frozenset(), TENANT_SIDE)
