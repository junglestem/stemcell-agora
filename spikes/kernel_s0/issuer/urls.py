from django.contrib.auth import views as auth_views
from django.urls import include, path
from oauth2_provider import urls as dot

from . import views

# Mount ONLY DOT's protocol endpoints at the root (so iss = the bare FQDN and discovery lives at the spec path).
# `oauth2_provider.urls` as a whole also ships a management UI (applications/, authorized_tokens/): a second
# identity write path that the report forbids, so it is deliberately not mounted.
protocol = (dot.base_urlpatterns + dot.oidc_urlpatterns, "oauth2_provider")

urlpatterns = [
    path("", include("apps.core.urls")),  # /healthz (touches the DB) — the scaffold's own check
    path("login/", auth_views.LoginView.as_view(), name="login"),
    path("sync/v1/identity", views.sync_identity),
    path("", include(protocol, namespace="oauth2_provider")),
]
