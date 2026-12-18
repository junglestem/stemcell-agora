from django.conf import settings
from django.urls import include, path

handler403 = "apps.core.views.permission_denied"
handler404 = "apps.core.views.not_found"

urlpatterns = [
    path("", include("config.shell_urls")),
    path("", include("apps.oidc.urls")),  # the OIDC issuer's protocol endpoints and the sync feed, at the root so `iss` is the bare FQDN
    path(f"{settings.BREAKGLASS_LOGIN_PATH}/", include("apps.breakglass.urls")),  # unlinked, unadvertised: see apps/breakglass
]
