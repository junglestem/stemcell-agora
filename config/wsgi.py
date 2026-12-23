import os

from django.core.wsgi import get_wsgi_application

from apps.moab.bakeoff_loop import start as start_model_bakeoff

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()
# Render's GitHub deploys restart this process. They do not run the release workflow.
start_model_bakeoff()
