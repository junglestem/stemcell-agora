"""jungleSTEM's own shell, including client intake and the style guide."""
from django.urls import path

from apps.console.views import style_guide
from config.shell_patterns import build_patterns

urlpatterns = [
    path("configure/style-guide/", style_guide, name="style_guide"),
    *build_patterns(intake=True, help_bundle=True),
]
