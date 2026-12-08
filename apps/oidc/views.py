import json
from urllib.parse import parse_qsl, urlencode, urlparse

from django.conf import settings
from django.http import HttpResponseRedirect, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_safe
from oauth2_provider.exceptions import OAuthToolkitError
from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.views import AuthorizationView, ConnectDiscoveryInfoView
from oauthlib.common import add_params_to_uri

from apps.accounts import services as accounts
from apps.tenancy import services as tenancy

from . import services
from .claims import ClaimsBuilder
from .models import ClientProfile, FeedChange

FEED_PAGE_MAX = 500


class AuthorizeView(AuthorizationView):
    """DOT's authorization endpoint with the step-up behaviour the report requires from K1 and the S0 fixes:

      * `prompt=login` and `max_age` force a fresh sign-in (`auth_time` advances), including when the user is already signed in;
        for an anonymous user the sign-in they are about to do already satisfies both, so they are not asked twice;
      * `prompt=none` for an anonymous user answers the protocol's `login_required` error instead of a login page.
    """

    def dispatch(self, request, *args, **kwargs):
        prompt = set(request.GET.get("prompt", "").split())
        wants_fresh = "login" in prompt or "max_age" in request.GET
        if not request.user.is_authenticated:
            if "none" in prompt:
                return self._login_required(request)
            if wants_fresh:
                return self._to_login(request, reauth=False)
            return super().dispatch(request, *args, **kwargs)
        if "login" in prompt or self._session_too_old(request):
            return self._to_login(request, reauth=True)
        return super().dispatch(request, *args, **kwargs)

    @staticmethod
    def _session_too_old(request) -> bool:
        raw = request.GET.get("max_age")
        if raw is None:
            return False
        try:
            max_age = int(raw)
        except ValueError:
            return False
        if max_age < 0:
            return False
        last = request.user.last_login
        return last is None or (timezone.now() - last).total_seconds() > max_age

    def _login_required(self, request):
        try:
            _scopes, credentials = self.validate_authorization_request(request)
        except OAuthToolkitError as error:  # bad client or redirect URI: an error page, never a redirect
            return self.error_response(error, application=None)
        params = [("error", "login_required"), ("iss", settings.AGORA_ISSUER)]
        if credentials.get("state"):
            params.append(("state", credentials["state"]))
        return HttpResponseRedirect(add_params_to_uri(credentials["redirect_uri"], params))

    def _to_login(self, request, *, reauth: bool):
        query = [(k, v) for k, v in parse_qsl(request.META.get("QUERY_STRING", ""), keep_blank_values=True) if k != "max_age"]
        query = [(k, " ".join(t for t in v.split() if t != "login")) if k == "prompt" else (k, v) for k, v in query]
        query = [(k, v) for k, v in query if not (k == "prompt" and not v)]
        target = urlparse(request.path)._replace(query=urlencode(query)).geturl()
        params = {"next": target}
        if reauth:
            params["reauth"] = "1"
        return HttpResponseRedirect(f"{settings.LOGIN_URL}?{urlencode(params)}")


class DiscoveryView(ConnectDiscoveryInfoView):
    """DOT's discovery document, narrowed to what Agora does: ID tokens are RS256 only (every client is registered RS256; DOT would also
    advertise HS256, which a relying party that trusts the list could be talked into, so the list does not offer it) and the only
    response type is `code` (see OIDC_RESPONSE_TYPES_SUPPORTED)."""

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        document = json.loads(response.content)
        document["id_token_signing_alg_values_supported"] = ["RS256"]
        document["grant_types_supported"] = ["authorization_code", "refresh_token", "client_credentials"]
        response.content = json.dumps(document)
        return response


def _unauthorized(error="invalid_token", status=401):
    response = JsonResponse({"error": error}, status=status)
    if status == 401:
        response["WWW-Authenticate"] = f'Bearer error="{error}"'
    return response


@require_safe
def sync_feed(request):
    """The ruling-5 identity feed: one-directional, authenticated, pull-based. Agora is the only writer; a client app consumes this into a
    read-only local cache (contract: docs/sync-feed.md).

    Auth: an OAuth client-credentials token. `sync:read` carries identity and effective grants for the caller's audience;
    `sync:credentials` additionally releases password hashes (ruling 5a), and only for active users who hold access in that audience.
    Paging is by change position: `after` (exclusive cursor) in, `next_cursor` out. Each response carries the CURRENT state of every
    entity that changed in the page, so replaying any page is harmless."""
    valid, r = get_oauthlib_core().verify_request(request, scopes=["sync:read"])
    if not valid:
        return _unauthorized()
    profile = ClientProfile.objects.filter(application_id=r.client.pk).first()
    if profile is None or profile.kind != ClientProfile.SYNC:
        return _unauthorized("insufficient_scope", 403)
    try:
        after = int(request.GET.get("after", 0))
        limit = max(1, min(int(request.GET.get("limit", FEED_PAGE_MAX)), FEED_PAGE_MAX))
        if after < 0:
            raise ValueError
    except ValueError:
        return _unauthorized("invalid_request", 400)
    with_hashes = "sync:credentials" in r.scopes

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
        grants = builder.grants(u)
        user_rows.append({
            "sub": str(u.pk), "email": u.email, "name": u.name, "is_active": u.is_active,
            "tenants": sorted(tenants_of.get(u.pk, [])) if u.is_active else [],
            "grants": grants,
            "password_hash": u.password if (with_hashes and u.is_active and grants and u.has_usable_password()) else None,
        })
    tenant_rows = [
        {"id": str(t.pk), "slug": t.slug, "name": t.name, "is_platform": t.is_platform, "is_active": t.is_active}
        for t in tenancy.tenants_by_ids(ids["tenant"]).values()
    ]
    node_rows = [
        {"id": str(n.pk), "tenant": str(n.tenant_id), "parent": str(n.parent_id) if n.parent_id else None, "kind": n.kind, "name": n.name, "is_active": n.is_active}
        for n in tenancy.nodes_by_ids(ids["node"]).values()
    ]
    next_cursor = changes[-1].seq if changes else after
    response = JsonResponse({
        "version": 1, "issuer": settings.AGORA_ISSUER, "audience": profile.audience, "epoch": str(services.feed_epoch()),
        "head": head, "next_cursor": next_cursor, "has_more": next_cursor < head,
        "tenants": tenant_rows, "nodes": node_rows, "users": user_rows,
    })
    response["Cache-Control"] = "no-store"
    return response
