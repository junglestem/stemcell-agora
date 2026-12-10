from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("password/reset/", views.reset_request, name="reset_request"),
    path("password/set/<uidb64>/<token>/", views.set_password, name="set_password"),
    path("account/profile", views.account_profile_view, name="account_profile_view"),  # My Settings; Canopy's path and URL name (apps/pages/urls.py)
    path("account/password/", views.change_password, name="change_password"),
]
