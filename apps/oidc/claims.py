"""Claims v1: ONE builder for the ID token, /userinfo and the sync feed, so what a token says and what a client cache holds
cannot disagree about who may do what.

    {"sub": <stable id>, "email": ..., "name": ..., "grants": {"<role key>": ["<node id>", ...]},
     "tier": "<tier>" | "", "rights": {"view": ["<node id>", ...]}}

Option A (owner ruling, Dec 9, 2026): the client apps no longer read a granted `canopy.*` / `moab.*` role. They read the user's `tier` (the
highest of the six held: tenant_owner, tenant_admin, site_manager, site_user; on the client side client_manager, client_site_user) and
`rights` (view / update / create / delete -> node ids), which are the kernel's own effective permissions with inheritance expanded once, the
tenant-wide read and the client read-only cut-down applied. The app string-matches: `node_id in rights["view"]`. It never walks the tree.

What each audience is shown (REACH below) is a projection of that one answer:
  * canopy: the tenant owner and the tenant administrator, view only (the nodes they can read). Everyone else is absent from Canopy.
  * moab:   every tier with at least read access (client tiers included), restricted to the nodes they can read, view only.
Outside its reach a user has an empty `tier` ("") and empty `rights`: no entitlement (see `entitled`), whatever else is stored for them.

`grants` stays as it was: the audience app's own stored roles, inheritance expanded. Nothing grants those roles any more and they add no
node to `rights` and entitle nobody. `moab.owner` is not among them: `access.0005` deletes those grants (stemcell-agora#145). The other
rows stored before Option A are not migrated. Kernel roles never appear in `grants`. A deactivated user, or one with no active membership,
gets an empty `grants`, an empty `tier` and empty `rights`.
"""
from apps.access import services as access

# audience -> (the tiers it reaches, or None for every tier; the verbs it is shown). An audience not listed reaches nobody (fail closed).
REACH = {
    "canopy": (frozenset({"tenant_owner", "tenant_admin"}), ("view",)),
    "moab": (None, ("view",)),
}


NO_TIER = ""  # not null: a JWT library (jwcrypto) rejects a null claim value, and the token, /userinfo and the feed row must carry one shape


class ClaimsBuilder:
    def __init__(self, audience: str):
        self.audience = audience
        self._resolver = access.grant_resolver(audience)
        self._access = access.access_resolver()
        self._reach = REACH.get(audience)

    def grants(self, user) -> dict:
        return self._resolver.grants_for(user.pk) if user.is_active else {}

    def access(self, user) -> tuple:
        """(tier, rights) as this audience is shown them: (NO_TIER, {}) for a user outside its reach."""
        if not user.is_active or self._reach is None:
            return NO_TIER, {}
        tiers, verbs = self._reach
        tier, rights = self._access.access_for(user.pk)
        if tier is None or (tiers is not None and tier not in tiers) or not rights["view"]:
            return NO_TIER, {}  # no tier, a tier this audience does not reach, or nothing readable: not in reach
        return tier, {verb: rights[verb] for verb in verbs}

    def build(self, user) -> dict:
        tier, rights = self.access(user)
        return {"sub": str(user.pk), "email": user.email, "name": user.name, "grants": self.grants(user), "tier": tier, "rights": rights}


def claims_for(user, audience: str) -> dict:
    return ClaimsBuilder(audience).build(user)


def entitled(claims: dict) -> bool:
    """Is this user in the audience's reach? The one entitlement test: the password grant, the reset endpoints and the feed's
    `password_hash` all use it, so an app never holds a credential for someone it would turn away. An empty `grants` does not decide it."""
    return claims["tier"] != NO_TIER
