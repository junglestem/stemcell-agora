"""Agora settings. Everything deployment-specific comes from the environment (or a gitignored .env).

STD-ARCH-12 note: INSTALLED_APPS is one literal list. App presence is never gated on a flag.

Scaffold note: django.contrib.auth / sessions / messages / admin are deliberately NOT installed. Identity (RBAC, SSO,
the user model) is the kernel tier's first real design question (jstem-devops #25, #53), and swapping AUTH_USER_MODEL
after the first migration is painful, so the identity design lands before the user model does.
"""
import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env reader (no dependency). Real environment variables win."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


# .env holds deployment secrets (placed by hand); .env.local holds local-dev settings. Both are gitignored.
_load_dotenv(BASE_DIR / ".env")
_load_dotenv(BASE_DIR / ".env.local")


def _bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(int(default))).strip().lower() in {"1", "true", "yes", "on"}


def _database(url: str) -> dict:
    parsed = urlparse(url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise RuntimeError("DATABASE_URL must be a postgres:// URL (one Postgres database per instance).")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parsed.path.lstrip("/")),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        # `?host=/dir` selects a unix-socket directory (used by the local dev database).
        "HOST": parse_qs(parsed.query).get("host", [parsed.hostname or ""])[0],
        "PORT": str(parsed.port or ""),
    }


DEBUG = _bool("DJANGO_DEBUG")
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY must be set in the environment.")
# DJANGO_ALLOWED_HOSTS lists custom domains (comma-separated). On Render the service's own name arrives as
# RENDER_EXTERNAL_HOSTNAME; nothing else is served.
ALLOWED_HOSTS = [
    h
    for h in (
        *(x.strip() for x in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")),
        os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip(),
    )
    if h
]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "apps.core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # serves collectstatic output (CSS, JS, logos) from gunicorn
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
            ],
        },
    },
]

DATABASES = {"default": _database(os.environ.get("DATABASE_URL", ""))}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
# Suite standard (Dec 5, 2026): UTC stored, viewer-local displayed. The server never assumes a deployment zone;
# display conversion happens in the viewer's browser (apps/core/static/core/local-time.js).
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# Compressed, but deliberately not the manifest variant: that one fails template rendering whenever collectstatic has not run (tests, dev).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

SECURE_CONTENT_TYPE_NOSNIFF = True
if not DEBUG:
    # Deployment posture. TLS ends at the host's proxy (Render): trust its forwarded scheme so Django sees HTTPS
    # (CSRF origin checks, secure cookies). There is deliberately no SECURE_SSL_REDIRECT: the host redirects, and
    # its plain-HTTP health check must not be bounced.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    CSRF_COOKIE_SECURE = True
CSRF_COOKIE_SAMESITE = "Lax"
