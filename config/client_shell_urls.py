"""A client deployment's shell. The intake wizard is not mounted here.

Do not import config.shell_urls. That module builds the jungleSTEM patterns and
would import apps.intake on a process where the app is not installed.
"""
from config.shell_patterns import build_patterns

urlpatterns = build_patterns(intake=False)
