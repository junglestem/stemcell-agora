from django.conf import settings
from oauth2_provider.oauth2_validators import OAuth2Validator

from .claims import claims_for


class AgoraValidator(OAuth2Validator):
    # DOT only emits a claim when a granted scope is mapped to it (oidc_claim_scope.get(k) in request.scopes);
    # an unmapped custom claim is silently dropped. Gotcha found in the spike. `grants` rides with plain `openid`.
    oidc_claim_scope = {**OAuth2Validator.oidc_claim_scope, "grants": "openid"}

    def get_additional_claims(self, request):
        """Called for the ID token AND /userinfo. `request.client` is the OAuth application: audience filtering."""
        module = settings.S0_CLIENT_MODULES[request.client.client_id]
        c = claims_for(request.user, module)
        return {"email": c["email"], "name": c["name"], "grants": c["grants"]}
