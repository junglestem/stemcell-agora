"""jungleSTEM's own shell, including the pre-tenant client intake routes."""
from config.shell_patterns import build_patterns

urlpatterns = build_patterns(intake=True)
