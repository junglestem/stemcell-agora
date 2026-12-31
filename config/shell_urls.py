"""jungleSTEM's own shell, including client intake and the Wiki."""
from django.urls import path

from apps.console.views import style_guide
from apps.moab.component_help import component_library, dashboard_examples
from config.shell_patterns import build_patterns

urlpatterns = [
    path("help/wiki/style-guide/", style_guide, name="style_guide"),
    path("help/wiki/component-library/", component_library, name="component_library"),
    path("help/wiki/dashboard-examples/", dashboard_examples, name="dashboard_examples"),
    path("configure/style-guide/", style_guide),
    path("help/component-library/", component_library),
    path("help/dashboard-examples/", dashboard_examples),
    *build_patterns(intake=True, help_bundle=True),
]
