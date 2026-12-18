from django.urls import include, path

from apps.canopy import door as canopy
from apps.canopy.views import help_page as canopy_help
from apps.moab import door as moab

urlpatterns = [
    path("observe/", include(canopy.observe_routes)),
    path("", include((moab.monitor_routes, "shell"))),
    path("help/canopy/", canopy_help, name="canopy_help"),
    path("help/moab/", include((moab.help_routes, "moab_help"))),
    path("settings/moab/", include((moab.settings_routes, "moab_settings"))),
    path("", include("apps.accounts.urls")),
    path("", include("apps.core.urls")),
    path("", include("apps.console.urls")),
    path("", include("apps.notifications.urls")),
    *canopy.shell_routes,
]
