import functools
import json
from urllib.parse import parse_qsl, urlencode, urlparse

from django.conf import settings
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_safe
from oauth2_provider.exceptions import OAuthToolkitError
from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.views import AuthorizationView, ConnectDiscoveryInfoView
from oauthlib.common import add_params_to_uri

from apps.accounts import services as accounts
from apps.tenancy import services as tenancy
from apps.units import services as units

from . import feedpage
from .claims import claims_for
from .claims import entitled as in_reach
from .models import ClientProfile
from .validators import AgoraValidator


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
        document["grant_types_supported"] = ["authorization_code", "refresh_token", "client_credentials", "password"]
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
        limit = int(request.GET.get("limit", feedpage.FEED_PAGE_MAX))
        if after < 0:
            raise ValueError
    except ValueError:
        return _unauthorized("invalid_request", 400)
    with_hashes = "sync:credentials" in r.scopes

    response = JsonResponse(feedpage.build_page(profile, after, limit, with_hashes=with_hashes))
    response["Cache-Control"] = "no-store"
    return response


@require_safe
def sync_reference(request):
    """Agora-provided reference data for a consumer stack: units, containers and quantity patterns (issue #52; contract: docs/units.md).
    Read-only, whole-document, pull. Same client authentication as the identity feed: a registered sync client with `sync:read`. The body is
    the deployment's tenant's current data; its `etag` (also the ETag header) changes exactly when the data does, so a consumer revalidates
    with If-None-Match and takes a 304 when nothing changed. A consumer never writes these; they are authored in Agora."""
    valid, r = get_oauthlib_core().verify_request(request, scopes=["sync:read"])
    if not valid:
        return _unauthorized()
    profile = ClientProfile.objects.filter(application_id=r.client.pk).first()
    if profile is None or profile.kind != ClientProfile.SYNC:
        return _unauthorized("insufficient_scope", 403)
    tenant = tenancy.deployment_tenant()
    if tenant is None:
        return JsonResponse({"error": "no_tenant"}, status=404)
    snapshot = units.reference_snapshot(tenant)
    etag = f'"{snapshot["etag"]}"'
    if etag in {t.strip() for t in request.headers.get("If-None-Match", "").split(",")}:
        response = HttpResponse(status=304)
    else:
        response = JsonResponse({"tenant": str(tenant.pk), **snapshot})
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    return response


# --- password reset for an app's login screen (docs/consumer-contract.md section 9) -------------------------------------------------
# The back-channel half of "Forgot password?" on a consumer's own login screen. Same client authentication as /token/ (HTTP basic or form
# post, django-oauth-toolkit's own check of the stored hash), and only a registered `login` client may call: that is the client that already
# holds the right to ask Agora about credentials for its audience. Agora renders nothing and the user never visits it; the browser never talks
# to Agora. Nothing in the answers says whether an account exists.

def _login_client(request):
    """The authenticated `login` client's profile, or None (the caller answers 401 invalid_client, the same as /token/)."""
    from oauthlib.common import Request

    # DOT reads the Authorization header under its Django META name and the form fields from the body, as /token/ hands them over.
    oauth = Request(request.build_absolute_uri(), http_method=request.method, body=request.POST.dict(), headers={"HTTP_AUTHORIZATION": request.META.get("HTTP_AUTHORIZATION", "")})
    oauth.client = None
    if not AgoraValidator().authenticate_client(oauth):
        return None
    profile = ClientProfile.objects.filter(application_id=oauth.client.pk).first()
    return profile if profile is not None and profile.kind == ClientProfile.LOGIN else None


def _reset_json(payload: dict, status=200):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


def _reset_endpoint(fields: tuple):
    """Shared shell: POST only, no CSRF (a server-to-server call with no cookie), the client authenticated, the named form fields present.

    A wrong method is answered here, not by @require_POST. That decorator returns Django's HTML 405 before this shell can set the JSON body
    and Cache-Control: no-store that docs/consumer-contract.md section 9 requires of every response."""
    def decorate(view):
        @csrf_exempt
        @functools.wraps(view)
        def wrapped(request):
            if request.method != "POST":
                response = _reset_json({"error": "method_not_allowed"}, 405)
                response["Allow"] = "POST"
                return response
            profile = _login_client(request)
            if profile is None:
                response = _reset_json({"error": "invalid_client"}, 401)
                response["WWW-Authenticate"] = 'Basic realm="agora"'
                return response
            values = {name: request.POST.get(name, "") for name in fields}
            if not all(values.values()) or "\x00" in "".join(values.values()):
                return _reset_json({"error": "invalid_request"}, 400)
            entitled = lambda user: in_reach(claims_for(user, profile.audience))  # noqa: E731 - the same entitlement as the credential check
            return view(profile, entitled, **values)
        return wrapped
    return decorate


@_reset_endpoint(("email",))
def reset_request(profile, entitled, *, email):
    """Issue: mail the account a reset code, if it is an active account that holds a role in this client's audience. Always `202 accepted`."""
    accounts.request_reset_code(email, audience=profile.audience, app_name=profile.audience.title(), entitled=entitled)
    return _reset_json({"status": "accepted"}, 202)


@_reset_endpoint(("email", "code"))
def reset_validate(profile, entitled, *, email, code):
    """Validate: is this (email, code) a live pair? Lets the app's screen move on to its new-password step. Does not spend the code."""
    try:
        accounts.check_reset_code(email, audience=profile.audience, code=code, entitled=entitled)
    except accounts.ResetCodeInvalid:
        return _reset_json({"error": "invalid_code"}, 400)
    return _reset_json({"valid": True})


@_reset_endpoint(("email", "code", "new_password"))
def reset_complete(profile, entitled, *, email, code, new_password):
    """Complete: spend the code and set the password. A password the validators refuse is `400 invalid_password` with their messages and the
    code stays live; any code problem is the one `400 invalid_code`."""
    try:
        accounts.complete_reset(email, audience=profile.audience, code=code, new_password=new_password, entitled=entitled)
    except accounts.ResetCodeInvalid:
        return _reset_json({"error": "invalid_code"}, 400)
    except accounts.PasswordRejected as exc:
        return _reset_json({"error": "invalid_password", "messages": exc.messages}, 400)
    return _reset_json({"status": "ok"})
