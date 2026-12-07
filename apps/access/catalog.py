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

PLATFORM, TENANT = "platform", "tenant"
CORPORATE_ONLY, ANYWHERE = "corporate", "any"

TENANT_OWNER = "agora.tenant_owner"
PLATFORM_ADMIN = "agora.platform_admin"


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class Role:
    key: str
    module: str
    scope: str
    placement: str
    reach_all: bool
    identity_class: bool
    label: str
    permissions: frozenset
    can_grant: frozenset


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
    if data.get("version") != 1:
        raise CatalogError("catalog.toml: unsupported version")
    modules = {k: {"label": v["label"], "audience": bool(v["audience"])} for k, v in data.get("modules", {}).items()}
    raw = data.get("roles", {})
    keys = set(raw)
    roles = {}
    for key, body in raw.items():
        module = body["module"]
        if module not in modules or not key.startswith(module + "."):
            raise CatalogError(f"{key}: must be prefixed by its module key and the module must exist")
        if body["scope"] not in (PLATFORM, TENANT) or body["placement"] not in (CORPORATE_ONLY, ANYWHERE):
            raise CatalogError(f"{key}: bad scope or placement")
        grants = set()
        for pattern in body.get("can_grant", []):
            matched = {k for k in keys if fnmatchcase(k, pattern)}
            if not matched:
                raise CatalogError(f"{key}: can_grant entry {pattern!r} matches no role")
            grants |= matched
        roles[key] = Role(
            key=key, module=module, scope=body["scope"], placement=body["placement"],
            reach_all=body.get("reach") == "all", identity_class=bool(body.get("identity_class")), label=body["label"],
            permissions=frozenset(body.get("permissions", [])), can_grant=frozenset(grants),
        )
    catalog = Catalog(roles=roles, modules=modules)
    problems = invariant_problems(catalog)
    if problems:
        raise CatalogError("catalog.toml invariants broken:\n  " + "\n  ".join(problems))
    return catalog


def invariant_problems(catalog: Catalog) -> list[str]:
    """The catalog invariants (see the file header). Returned, not raised, so tests can assert each one individually."""
    problems = []
    for role in catalog.roles.values():
        for granted in role.can_grant:
            target = catalog.roles[granted]
            if not target.can_grant <= role.can_grant:
                extra = sorted(target.can_grant - role.can_grant)
                problems.append(f"{role.key} may grant {granted}, whose own grant list exceeds its own: {extra}")
            if role.scope == TENANT and target.scope == PLATFORM:
                problems.append(f"tenant-scope role {role.key} may grant platform-scope role {granted}")
        if role.scope == PLATFORM and role.module in catalog.audiences:
            problems.append(f"platform-scope role {role.key} belongs to an audience module (it would reach client tokens)")
        if role.reach_all and role.scope != PLATFORM:
            problems.append(f"{role.key}: only platform-scope roles may have reach = all")
        if role.identity_class and not all(p.startswith("identity.") for p in role.permissions):
            problems.append(f"{role.key}: an identity-class role carries only identity.* permissions (admin does not imply use)")
        if role.module in catalog.audiences and role.permissions:
            problems.append(f"{role.key}: client-module roles carry no kernel permissions")
    return problems


@lru_cache(maxsize=1)
def load() -> Catalog:
    return parse(CATALOG_PATH.read_text())
