"""Root URLconf for a client deployment. Pair with config.client_settings."""
from django.conf import settings
from django.urls import include, path

handler403 = "apps.core.views.permission_denied"
handler404 = "apps.core.views.not_found"

urlpatterns = [
    path("", include("config.client_shell_urls")),
    path("", include("apps.oidc.urls")),
    path(f"{settings.BREAKGLASS_LOGIN_PATH}/", include("apps.breakglass.urls")),
]
