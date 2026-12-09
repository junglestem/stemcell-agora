from django.conf import settings
from django.urls import include, path

handler403 = "apps.core.views.permission_denied"
handler404 = "apps.core.views.not_found"

urlpatterns = [
    path("", include("apps.core.urls")),  # /healthz and the suite registry (/.well-known/stemcell-suite.json)
    path("", include("apps.accounts.urls")),  # /login/ /logout/ /password/... (local auth; SSO users have no usable local password)
    path("", include("apps.oidc.urls")),  # the OIDC issuer's protocol endpoints and the sync feed, at the root so `iss` is the bare FQDN
    path(f"{settings.BREAKGLASS_LOGIN_PATH}/", include("apps.breakglass.urls")),  # unlinked, unadvertised: see apps/breakglass
    path("", include("apps.notifications.urls")),  # the events panel fragment (signed-in)
    path("", include("apps.console.urls")),  # the one management UI (tenant scope only)
]
