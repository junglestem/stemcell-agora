from django.urls import path

from . import views

urlpatterns = [
    path("login", views.login),
    path("login/cache", views.login_cache),
    path("oidc/callback", views.callback),
    path("whoami", views.whoami),
    path("check/<str:role>/<str:node>", views.check),
    path("logout", views.logout),
    path("sync/status", views.sync_status),
    path("_spike/write-probe", views.write_probe),
]
