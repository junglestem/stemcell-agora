"""Client app (Moab-shaped) stack for the S0 spike. No django.contrib.auth: there is no local user table at all."""
import os

from config.settings import *  # noqa: F401,F403
from config.settings import MIDDLEWARE as _BASE_MW

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "spikes.kernel_s0.rp",
]
MIDDLEWARE = [m for m in _BASE_MW if "whitenoise" not in m]
MIDDLEWARE.insert(1, "django.contrib.sessions.middleware.SessionMiddleware")
ROOT_URLCONF = "spikes.kernel_s0.rp.urls"
SESSION_COOKIE_NAME = "moab_sid"
CSRF_COOKIE_NAME = "moab_csrf"

S0_ISSUER = os.environ["S0_ISSUER"]  # public FQDN: what `iss` must equal, and where the browser is sent
S0_ISSUER_INTERNAL = os.environ["S0_ISSUER_INTERNAL"]  # where this server reaches the issuer (the stack's internal net)
S0_CLIENT_ID = "moab-s0"
S0_CLIENT_SECRET = os.environ.get("S0_CLIENT_SECRET", "")
S0_REDIRECT_URI = os.environ["S0_REDIRECT_URI"]
S0_SYNC_CLIENT_ID = "moab-s0-sync"
S0_SYNC_CLIENT_SECRET = os.environ.get("S0_SYNC_CLIENT_SECRET", "")
S0_SYNC_MAX_STALE_SECONDS = int(os.environ.get("S0_SYNC_MAX_STALE_SECONDS", str(7 * 86400)))
S0_CACHE_SESSION_SECONDS = int(os.environ.get("S0_CACHE_SESSION_SECONDS", str(8 * 3600)))
S0_HTTP_TIMEOUT = float(os.environ.get("S0_HTTP_TIMEOUT", "1.5"))

if os.environ.get("S0_WRITE_PROBE") != "1":
    ROOT_URLCONF = "spikes.kernel_s0.rp.urls_noprobe"
