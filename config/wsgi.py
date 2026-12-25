import os

from django.conf import settings
from django.core.wsgi import get_wsgi_application

from apps.moab.bakeoff_loop import start as start_model_bakeoff

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()
from apps.commondata.capture_health_loop import start as start_capture_health  # noqa: E402

# Render's Gunicorn workers run both background loops.
start_model_bakeoff()
start_capture_health(settings.AGORA_DB_ALIAS)
