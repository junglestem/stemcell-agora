from django.urls import path

from . import views

app_name = "breakglass"

# Mounted by config/urls.py under settings.BREAKGLASS_LOGIN_PATH: a configured, unlinked path (never advertised in any page or in robots).
urlpatterns = [
    path("", views.home, name="home"),
    path("login/", views.login, name="login"),
    path("logout/", views.logout, name="logout"),
    path("clients/", views.clients, name="clients"),
    path("clients/<str:client_id>/rotate/", views.rotate_secret, name="rotate_secret"),
    path("clients/<str:client_id>/redirects/", views.set_redirects, name="set_redirects"),
]
