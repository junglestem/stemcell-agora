"""Issuer (Agora) stack for the S0 spike. Extends the scaffold settings; the scaffold itself stays identity-free."""
import os
from pathlib import Path

from config.settings import *  # noqa: F401,F403  (scaffold base: DB from DATABASE_URL, whitenoise, UTC)
from config.settings import INSTALLED_APPS as _BASE_APPS, MIDDLEWARE as _BASE_MW

# NOTE: not the scaffold's literal list (ARCH-12 governs config/settings.py); spike-only.
INSTALLED_APPS = [
    *_BASE_APPS,
    "django.contrib.auth",
    "django.contrib.sessions",
    "oauth2_provider",
    "spikes.kernel_s0.issuer",
]
MIDDLEWARE = [
    *_BASE_MW,
]
MIDDLEWARE.insert(2, "django.contrib.sessions.middleware.SessionMiddleware")
MIDDLEWARE.insert(5, "django.contrib.auth.middleware.AuthenticationMiddleware")

ROOT_URLCONF = "spikes.kernel_s0.issuer.urls"
AUTH_USER_MODEL = "s0_idp.User"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
SESSION_COOKIE_NAME = "agora_sid"  # distinct names only because the harness shares one host (127.0.0.1) for both stacks
CSRF_COOKIE_NAME = "agora_csrf"

# Ruling 4: the issuer is the stack's own Agora FQDN under jstem.io. Permanent once clients bind to it.
S0_ISSUER = os.environ["S0_ISSUER"]  # e.g. https://agora.s0spike.jstem.io
S0_TOKEN_SECONDS = int(os.environ.get("S0_TOKEN_SECONDS", "300"))  # report: "short-lived (minutes)"
# client_id -> audience module. In K1 this belongs on the client registration, declared in a file.
S0_CLIENT_MODULES = {
    "moab-s0": "moab",
    "moab-s0-sync": "moab",
    "canopy-s0": "canopy",
}

_key = Path(os.environ["S0_OIDC_KEY_FILE"]).read_text()  # generated per deploy by the harness; never committed
_inactive = [Path(p).read_text() for p in os.environ.get("S0_OIDC_KEY_INACTIVE_FILES", "").split(",") if p]

OAUTH2_PROVIDER = {
    "OIDC_ENABLED": True,
    "OIDC_ISS_ENDPOINT": S0_ISSUER,
    "OIDC_RSA_PRIVATE_KEY": _key,
    "OIDC_RSA_PRIVATE_KEYS_INACTIVE": _inactive,  # published in JWKS during an overlap window
    "OAUTH2_VALIDATOR_CLASS": "spikes.kernel_s0.issuer.validators.AgoraValidator",
    "SCOPES": {
        "openid": "OpenID Connect",
        "profile": "Name",
        "email": "Email",
        "sync:read": "Read the identity feed (identity + effective grants)",
        "sync:credentials": "Also receive credential-check data in the identity feed",
    },
    "DEFAULT_SCOPES": ["openid"],
    "PKCE_REQUIRED": True,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,  # without this DOT also accepts code_challenge_method=plain
    "ACCESS_TOKEN_EXPIRE_SECONDS": S0_TOKEN_SECONDS,
    "ID_TOKEN_EXPIRE_SECONDS": S0_TOKEN_SECONDS,
    "REFRESH_TOKEN_EXPIRE_SECONDS": 24 * 3600,
    "ROTATE_REFRESH_TOKEN": True,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "OIDC_RP_INITIATED_LOGOUT_ENABLED": False,
}
