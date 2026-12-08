from oauth2_provider.oauth2_validators import OAuth2Validator

from .claims import claims_for
from .models import ClientProfile


def profile_of(client) -> ClientProfile | None:
    return ClientProfile.objects.filter(application_id=client.pk).first() if client is not None else None


class AgoraValidator(OAuth2Validator):
    # DOT only emits a claim when a granted scope is mapped to it (S0 finding: an unmapped custom claim is silently dropped).
    oidc_claim_scope = {**OAuth2Validator.oidc_claim_scope, "grants": "openid"}

    def get_discovery_claims(self, request):
        """What discovery's `claims_supported` says (docs/schema/claims-v1.md); DOT's default would advertise `sub` alone."""
        return ["sub", "email", "name", "grants", "auth_time", "nonce"]

    def get_additional_claims(self, request):
        """Called for the ID token and /userinfo. `request.client` is the OAuth application, which is the audience filter. A client
        with no profile gets no claims at all (fail closed)."""
        profile = profile_of(request.client)
        if profile is None or profile.kind != ClientProfile.WEB:
            return {}
        claims = claims_for(request.user, profile.audience)
        return {"email": claims["email"], "name": claims["name"], "grants": claims["grants"]}

    def validate_scopes(self, client_id, scopes, client, request, *args, **kwargs):
        """A client may only ever ask for the scopes its declaration allows (a web app can never ask for the identity feed)."""
        profile = profile_of(client)
        if profile is None or not set(scopes) <= set(profile.scopes.split()):
            return False
        return super().validate_scopes(client_id, scopes, client, request, *args, **kwargs)

    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        """DOT does not check `is_active` on refresh (S0 finding). Deactivation also revokes tokens; this is the second lock."""
        if not super().validate_refresh_token(refresh_token, client, request, *args, **kwargs):
            return False
        user = getattr(request, "user", None)
        return user is not None and user.is_active

    # prompt=none (silent authentication): DOT leaves these unimplemented, so it answers HTTP 500 (S0 finding). Every client is first
    # party and skips the consent screen, so an authenticated session has already authorized; the anonymous case never reaches here
    # (AuthorizeView answers login_required first).
    def validate_silent_authorization(self, request):
        return True

    def validate_silent_login(self, request):
        return True
