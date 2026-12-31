"""Boot the Render web application before forking request workers."""

preload_app = True


def on_starting(server):
    from django.db import connections
    from django.db.utils import load_backend
    from django.urls import get_resolver

    # WSGI setup is already complete. Resolve the lazy root URLconf and import
    # backend code without constructing connections or opening database sockets.
    get_resolver().url_patterns
    for database in connections.settings.values():
        load_backend(database["ENGINE"])


def post_worker_init(worker):
    from django.conf import settings

    from apps.commondata.capture_health_loop import start as start_capture_health
    from apps.moab.bakeoff_loop import start as start_model_bakeoff

    # These daemons own worker-local threads and database connections.
    start_model_bakeoff()
    start_capture_health(settings.AGORA_DB_ALIAS)
