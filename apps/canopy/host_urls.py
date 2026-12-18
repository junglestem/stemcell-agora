from django.urls import include, path

from .door import legacy_routes
from .views import help_page, home

urlpatterns = [
    path("", home, {"legacy_commands": True}, name="legacy_canopy_home"),
    path("application/help/view", help_page, name="app_help_view"),
    path("", include("config.shell_urls")),
    *legacy_routes,
]
handler403 = "apps.canopy.views.closed"
handler404 = "apps.canopy.views.missing"
