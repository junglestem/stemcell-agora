"""One due model tune a minute, on the process jungleSTEM's Render deploy restarts.

Render's GitHub integration deploys ``agora-web``, ``agora-collector``, and
``agora-relay``. Those deploys do not run ``tools/render/release.py``, and this
deployment has no bakeoff cron. The web service is the process with ``agora_app``
and ``moab_ro``. Gunicorn loads this loop. The collector and the relay do not.
The management command holds one advisory lock, so two web workers still run
one battery at a time.
"""
import sys
import threading
from pathlib import Path

INTERVAL_SECONDS = 60
_started = False


def gunicorn_worker(argv):
    return any(Path(part).name == "gunicorn" for part in argv)


def should_start(environ, argv):
    if environ.get("AGORA_PROCESS_ROLE", "web") != "web":
        return False
    if not environ.get("AGORA_APP_DATABASE_URL"):
        return False
    return gunicorn_worker(argv)


def run_once():
    from django.core.management import call_command
    from django.db import connections

    try:
        call_command("run_model_bakeoff")
    finally:
        connections.close_all()


def loop(run=run_once, sleep=None):
    import time

    sleep = time.sleep if sleep is None else sleep
    while True:
        try:
            run()
        except (Exception, SystemExit) as exc:
            sys.stderr.write(f"model bakeoff tick failed {type(exc).__name__}\n")
        sleep(INTERVAL_SECONDS)


def start(environ=None, argv=None):
    """Start the daemon when this process is the deployed web server."""
    global _started
    import os

    if _started:
        return False
    if not should_start(os.environ if environ is None else environ, sys.argv if argv is None else argv):
        return False
    _started = True
    threading.Thread(target=loop, name="agora-model-bakeoff", daemon=True).start()
    return True
