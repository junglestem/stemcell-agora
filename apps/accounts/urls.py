from django.urls import path
from django.views.generic import RedirectView

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("password/reset/", views.reset_request, name="reset_request"),
    path("password/set/<uidb64>/<token>/", views.set_password, name="set_password"),
    path("settings/", views.account_profile_view, name="account_profile_view"),
    path("account/profile", RedirectView.as_view(pattern_name="accounts:account_profile_view", permanent=True)),
    path("account/password/", views.change_password),
    path("settings/security/", views.change_password, name="change_password"),
]
