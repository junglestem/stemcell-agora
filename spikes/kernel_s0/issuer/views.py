from django.conf import settings
from django.http import JsonResponse
from oauth2_provider.oauth2_backends import OAuthLibCore
from oauthlib.oauth2 import Server

from .claims import ClaimsBuilder
from .models import User
from .validators import AgoraValidator

PAGE_MAX = 500


def sync_identity(request):
    """One-way identity feed for a client app's read-only cache.

    Auth: OAuth client-credentials token. `sync:read` = identity + effective grants for the caller's audience;
    `sync:credentials` additionally releases password hashes, and only for users who are active and hold >=1 grant in that audience
    (a user who is deactivated or loses their last grant is emitted with a null hash, which overwrites the cached one)."""
    core = OAuthLibCore(Server(AgoraValidator()))
    valid, r = core.verify_request(request, scopes=["sync:read"])
    if not valid:
        return JsonResponse({"error": "invalid_token"}, status=401)
    module = settings.S0_CLIENT_MODULES[r.client.client_id]
    with_hashes = "sync:credentials" in r.scopes
    after = int(request.GET.get("after", 0))
    limit = min(int(request.GET.get("limit", PAGE_MAX)), PAGE_MAX)
    builder = ClaimsBuilder(module)
    rows = []
    for u in User.objects.filter(sync_seq__gt=after).order_by("sync_seq")[:limit]:
        claims = builder.build(u)
        has_access = bool(claims["grants"])
        rows.append(
            {
                "seq": u.sync_seq,
                "sub": claims["sub"],
                "email": u.email,
                "name": u.name,
                "is_active": u.is_active,
                "claims": claims,
                "password_hash": u.password if (with_hashes and has_access and u.is_active) else None,
            }
        )
    return JsonResponse({"issuer": settings.S0_ISSUER, "module": module, "users": rows})
