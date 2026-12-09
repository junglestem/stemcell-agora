from django.contrib.auth.models import update_last_login
from oauth2_provider.oauth2_validators import OAuth2Validator

from apps.accounts import services as accounts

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
        if profile is None or profile.kind not in (ClientProfile.WEB, ClientProfile.LOGIN):
            return {}
        claims = claims_for(request.user, profile.audience)
        return {"email": claims["email"], "name": claims["name"], "grants": claims["grants"]}

    def validate_user(self, username, password, client, request, *args, **kwargs):
        """The back-channel credential check (OAuth password grant, docs/consumer-contract.md section 3): an app's own login screen sends what the
        user typed and Agora, the sole credential authority, checks it with Django's `authenticate` (the one EmailBackend, so the same hasher, the
        same active-user rule and the same constant-time handling of an unknown account as Agora's own screen), throttled per account.

        Three locks beyond the password, none of which says which one failed (every refusal is the same `invalid_grant`):
          * only a `login` client, which DOT already restricts to the password grant by its registration (a web or sync client, an unknown
            client or a wrong secret never reaches here);
          * the user must hold at least one role in the client's audience, the same entitlement that gives a user a password hash in that app's
            cache, so Agora never vouches for someone the app would refuse anyway;
          * an inactive user never authenticates (the backend)."""
        profile = profile_of(client)
        if profile is None or profile.kind != ClientProfile.LOGIN or "\x00" in username:  # NUL: no such account, and the database refuses the lookup
            return False
        user = accounts.authenticate_backchannel(username, password)
        if user is None or not claims_for(user, profile.audience)["grants"]:
            return False
        update_last_login(None, user)  # the ID token's `auth_time`: this sign-in just happened
        request.user = user
        return True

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
