"""One feed PAGE, built once and delivered two ways: pulled (`GET /sync/v1/feed`, the initial-sync and recovery path) and pushed (apps.oidc.push,
the change path). Both carry exactly this shape, so a client has one `apply(page)` for both and the two cannot disagree.

A page is the CURRENT state of every entity that changed in the positions `(after, next_cursor]`. `after` is what makes order checkable: a
client applies a page only when `after` equals its own cursor (see docs/sync-feed.md, "The one apply rule")."""
from django.conf import settings

from apps.accounts import services as accounts
from apps.tenancy import services as tenancy

from . import services
from .claims import ClaimsBuilder, entitled
from .models import FeedChange

FEED_PAGE_MAX = 500
VERSION = 1


def build_page(profile, after: int, limit: int, *, with_hashes: bool) -> dict:
    limit = max(1, min(limit, FEED_PAGE_MAX))
    changes = list(FeedChange.objects.filter(seq__gt=after).order_by("seq")[:limit])
    head = services.feed_head()
    ids = {"user": [], "node": [], "tenant": []}
    for ch in changes:
        if ch.entity_id not in ids[ch.kind]:
            ids[ch.kind].append(ch.entity_id)

    builder = ClaimsBuilder(profile.audience)
    users = accounts.users_by_ids(ids["user"])
    tenants_of = {}
    for user_id, tenant_id in accounts.active_memberships():
        tenants_of.setdefault(user_id, []).append(str(tenant_id))
    user_rows = []
    for uid in ids["user"]:
        u = users.get(uid)
        if u is None:
            continue
        claims = builder.build(u)
        user_rows.append({
            "sub": str(u.pk), "email": u.email, "name": u.name, "is_active": u.is_active,
            "tenants": sorted(tenants_of.get(u.pk, [])) if u.is_active else [],
            "grants": claims["grants"], "tier": claims["tier"], "rights": claims["rights"],
            "password_hash": u.password if (with_hashes and u.is_active and entitled(claims) and u.has_usable_password()) else None,
        })
    tenant_rows = [
        {"id": str(t.pk), "slug": t.slug, "name": t.name, "is_active": t.is_active}
        for t in tenancy.tenants_by_ids(ids["tenant"]).values()
    ]
    node_rows = [
        {"id": str(n.pk), "tenant": str(n.tenant_id), "parent": str(n.parent_id) if n.parent_id else None, "kind": n.kind, "name": n.name, "is_active": n.is_active}
        for n in tenancy.nodes_by_ids(ids["node"]).values()
    ]
    next_cursor = changes[-1].seq if changes else after
    return {
        "version": VERSION, "issuer": settings.AGORA_ISSUER, "audience": profile.audience, "epoch": str(services.feed_epoch()),
        "after": after, "head": head, "next_cursor": next_cursor, "has_more": next_cursor < head,
        "policy": {"cached_login_max_age_seconds": settings.CACHED_LOGIN_MAX_AGE_SECONDS},
        "tenants": tenant_rows, "nodes": node_rows, "users": user_rows,
    }
