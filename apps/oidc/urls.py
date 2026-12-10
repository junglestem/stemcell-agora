from django.urls import include, path
from oauth2_provider import views as dot_views

from . import views

# Only DOT's protocol endpoints are mounted, at the root (so `iss` is the bare FQDN and discovery sits at the spec path). DOT's own
# management UI (applications/, authorized_tokens/) is a second identity-adjacent write path and is deliberately NOT mounted; neither
# are the device-flow and introspection endpoints, which no K1 client uses (machine consumers use the sync feed).
protocol = [
    path("authorize/", views.AuthorizeView.as_view(), name="authorize"),
    path("token/", dot_views.TokenView.as_view(), name="token"),
    path("revoke_token/", dot_views.RevokeTokenView.as_view(), name="revoke-token"),
    path("userinfo/", dot_views.UserInfoView.as_view(), name="user-info"),
    path(".well-known/openid-configuration", views.DiscoveryView.as_view(), name="oidc-connect-discovery-info"),
    path(".well-known/jwks.json", dot_views.JwksInfoView.as_view(), name="jwks-info"),
]

urlpatterns = [
    path("", include((protocol, "oauth2_provider"), namespace="oauth2_provider")),
    path("sync/v1/feed", views.sync_feed, name="sync_feed"),
    path("sync/v1/reference/units", views.sync_reference, name="sync_reference_units"),
    # The consumer-facing half of "Forgot password?" on an app's own login screen: server to server, registered login clients only.
    path("backchannel/password-reset/request/", views.reset_request, name="backchannel_reset_request"),
    path("backchannel/password-reset/validate/", views.reset_validate, name="backchannel_reset_validate"),
    path("backchannel/password-reset/complete/", views.reset_complete, name="backchannel_reset_complete"),
]
