"""Claims v1: ONE builder for the ID token, /userinfo and the sync feed, so what a token says and what a client cache holds
cannot disagree about who may do what.

    {"sub": <stable id>, "email": ..., "name": ..., "grants": {"<role key>": ["<node id>", ...]}}

`grants` are effective: inheritance already expanded (a corporate grant appears at every active site below it), restricted to the
audience app's own roles. Kernel roles (tenant owner and admin, locations) never appear: they belong to the `agora` module, which is not an audience. A deactivated
user, or one with no active membership, gets an empty `grants`.
"""
from apps.access import services as access


class ClaimsBuilder:
    def __init__(self, audience: str):
        self.audience = audience
        self._resolver = access.grant_resolver(audience)

    def grants(self, user) -> dict:
        return self._resolver.grants_for(user.pk) if user.is_active else {}

    def build(self, user) -> dict:
        return {"sub": str(user.pk), "email": user.email, "name": user.name, "grants": self.grants(user)}


def claims_for(user, audience: str) -> dict:
    return ClaimsBuilder(audience).build(user)
