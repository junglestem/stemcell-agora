"""Shell routes shared by jungleSTEM and a client deployment.

`build_patterns` is not called at import. jungleSTEM's URLconf asks for the intake
routes; a client URLconf does not. Importing this module must not import apps.intake.
"""
from django.urls import include, path

from apps.access.services import has_tenant_owner_tier
from apps.canopy import door as canopy
from apps.canopy.views import help_page as canopy_help
from apps.moab import door as moab
from apps.moab.component_help import component_library, dashboard_examples
from apps.moab.services import deployment_dictionary_catalog


def build_patterns(*, intake: bool, help_bundle: bool = False):
    patterns = [
        path("observe/", include(canopy.observe_routes)),
        path("", include((moab.monitor_routes, "shell"))),
        path("help/canopy/", canopy_help, name="canopy_help"),
        path("help/component-library/", component_library, name="component_library"),
        path("help/dashboard-examples/", dashboard_examples, name="dashboard_examples"),
        path("help/moab/", include((moab.help_routes, "moab_help"))),
        path("settings/moab/", include((moab.settings_routes, "moab_settings"))),
        path("", include("apps.accounts.urls")),
        path("", include("apps.core.urls"), {
            "owner_check": has_tenant_owner_tier,
            "schema_catalog": deployment_dictionary_catalog,
            "integration_catalog": deployment_dictionary_catalog if help_bundle else None,
        }),
        path("", include("apps.console.urls")),
        path("", include("apps.notifications.urls")),
        *canopy.shell_routes,
    ]
    if intake:
        patterns.append(path("", include("apps.intake.urls")))
    return patterns
