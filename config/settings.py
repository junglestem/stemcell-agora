"""Agora settings. Everything deployment-specific comes from the environment (or a gitignored .env).

STD-ARCH-12 note: INSTALLED_APPS is one literal list. App presence is never gated on a flag.

K1 note: this is the skinny standalone kernel (identity, org-tree RBAC, locations, the OIDC issuer).
django.contrib.auth and sessions are installed because the issuer needs them; django.contrib.admin and messages are
deliberately NOT: there is exactly one management UI (apps.console), and it only writes through the policy path.
AUTH_USER_MODEL is custom from the first migration (apps.accounts.User).
"""
import os
import warnings
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from config.doors import CLOSED_DOOR_HOSTS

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
for host in CLOSED_DOOR_HOSTS:
    if host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(host)

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "oauth2_provider",
    # The kernel tier. A module is present when its app is listed here; there are no flags. Layering (enforced by
    # lint-imports): console > breakglass/oidc > units > locations > access > accounts > tenancy; outbox and core are leaves.
    "apps.core",
    "apps.commondata",
    "apps.moab",
    "apps.outbox",
    "apps.tenancy",
    "apps.accounts",
    "apps.access",
    "apps.locations",
    "apps.units",
    "apps.oidc",
    "apps.breakglass",
    "apps.logs",
    "apps.rules",
    "apps.notifications",
    "apps.console",
    # Client intake is jungleSTEM's own deployment. Client stacks use config.client_settings,
    # which drops this app. It is a literal entry here, not a flag (ARCH-12).
    "apps.intake",
    # The engine tier (engines E2, #86): present only when listed. A kernel-only stack omits it and runs unchanged.
    "apps.workflow",
    # Canopy (Phase C): twin registry and control drafts.
    "apps.canopy",
]

# Collector worker only. Canopy puts huey.contrib.djhuey on the shared list and requires REDIS_URL in every
# process, including the web process, which then enqueues. Agora does not: the web role does not import Huey,
# does not read REDIS_URL, and cannot enqueue. This is the owner-approved deviation (engines execution spec).
# The role is which process is running, not a module flag. Mail stays on the outbox cron until E4; this block
# does not start that worker.
if os.environ.get("AGORA_PROCESS_ROLE", "web") == "collector":
    INSTALLED_APPS += ["huey.contrib.djhuey"]
    _REDIS_URL = os.environ.get("REDIS_URL", "").strip()
    if not _REDIS_URL:
        raise RuntimeError("REDIS_URL must be set on the collector worker.")
    HUEY = {
        "name": "agora-collector",
        "huey_class": "huey.RedisHuey",
        "url": _REDIS_URL,
        "immediate": False,
        "consumer": {
            "worker_type": "thread",
            "scheduler_interval": 5,
        },
    }

MIDDLEWARE = [
    "config.doors.ClosedDoorRedirect",
    "config.db_middleware.AgoraDatabaseBoundary",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # serves collectstatic output (CSS, JS, logos) from gunicorn
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.accounts.middleware.HtmxLoginRedirectMiddleware",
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
                "apps.core.context_processors.chrome",
                "apps.core.context_processors.theme_lock",  # public intake stays on the anonymous mode
                "apps.core.context_processors.instance",  # the stack's own name (the login screen shows it)
                "apps.core.context_processors.favicon",
                "apps.console.context_processors.logo_theme",
                "apps.console.context_processors.shell",
            ],
        },
    },
]

# A runtime process routes Agora explicitly and keeps Django's fallback inert.
# The isolated migration job and local one-connection test setup use default.
# The collector branch below leaves that default dummy. Owner and assisted-policy
# reads follow it, so a tune runs on the web process (AGORA_APP_DATABASE_URL plus
# moab_ro), including the gunicorn loop this deployment restarts. The collector does not.
AGORA_DB_ALIAS = "agora_app" if os.environ.get("AGORA_APP_DATABASE_URL") else "default"
if AGORA_DB_ALIAS == "agora_app":
    DATABASES = {
        "default": {"ENGINE": "django.db.backends.dummy"},
        "agora_app": {**_database(os.environ["AGORA_APP_DATABASE_URL"]), "TEST": {"MIRROR": "default"}},
    }
elif os.environ.get("AGORA_COLLECTOR_DATABASE_URL") and not os.environ.get("DATABASE_URL"):
    DATABASES = {"default": {"ENGINE": "django.db.backends.dummy"}}
else:
    DATABASES = {"default": _database(os.environ.get("DATABASE_URL", ""))}
for _alias in ("moab_ro", "moab_app", "canopy_app", "agora_collector"):
    if _url := os.environ.get(f"{_alias.upper()}_DATABASE_URL"):
        DATABASES[_alias] = {**_database(_url), "TEST": {"MIRROR": "default"}}
DATABASE_ROUTERS = ["config.db_router.ModuleRouter"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
# Suite standard (Dec 5, 2026): UTC stored, viewer-local displayed. The server never assumes a deployment zone;
# display conversion happens in the viewer's browser (apps/core/static/core/local-time.js).
TIME_ZONE = "UTC"
CAPTURE_SNAPSHOT_TIME_ZONE = os.environ.get("CAPTURE_SNAPSHOT_TIME_ZONE", "America/New_York")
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


# --- Identity -------------------------------------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.EmailBackend"]  # local auth stays enabled (suite break-glass standard)
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
# One hasher, pinned: preserve compatibility with existing stored passwords.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.PBKDF2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_RESET_TIMEOUT = 3 * 24 * 3600  # invite and reset links live three days; single use (the token binds the password hash)

SESSION_COOKIE_AGE = int(os.environ.get("AGORA_SESSION_HOURS", "12")) * 3600
SESSION_COOKIE_SAMESITE = "Lax"  # Lax, not Strict: the OIDC authorize redirect arrives as a cross-site top-level GET
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
SESSION_SAVE_EVERY_REQUEST = False

# Login throttle (apps.core.throttle): failures per key (email) and per client address within the window.
LOGIN_THROTTLE_MAX_FAILURES = int(os.environ.get("AGORA_LOGIN_MAX_FAILURES", "8"))
LOGIN_THROTTLE_WINDOW_SECONDS = int(os.environ.get("AGORA_LOGIN_WINDOW_SECONDS", "900"))

# The stack's own name, shown small under the product name on Agora's login screen (issue #40): "jungleSTEM" on jungleSTEM's deployment, the
# client's name on theirs. Display only; empty hides the line. Not the issuer and not a tenant name (a stack may serve one client's several
# companies), so it is set per deployment.
AGORA_INSTANCE_NAME = os.environ.get("AGORA_INSTANCE_NAME", "").strip()[:60]

# Password-reset codes for app login screens (docs/consumer-contract.md section 9): how long a code lives, and how many wrong guesses burn it.
RESET_CODE_MINUTES = int(os.environ.get("AGORA_RESET_CODE_MINUTES", "30"))
RESET_CODE_MAX_ATTEMPTS = 5

# --- The OIDC issuer (ruling 4: this deployment's own FQDN under jstem.io; configured, never hardcoded) -------------------
ISSUER_DOMAIN = ".jstem.io"


def _issuer(value: str) -> str:
    """The issuer is permanent once clients bind to it, so a wrong one fails at startup, not at first login."""
    if not value:
        if DEBUG:
            return "http://localhost:8000"
        raise RuntimeError("AGORA_ISSUER must be set: this stack's own Agora FQDN, e.g. https://agora.<client>.jstem.io")
    parsed = urlparse(value)
    local_dev = DEBUG and parsed.hostname in {"localhost", "127.0.0.1"}
    if not local_dev:
        if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(ISSUER_DOMAIN):
            raise RuntimeError(f"AGORA_ISSUER must be an https URL on a host under {ISSUER_DOMAIN} (ruling 4); got {value!r}.")
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment or parsed.username:
            raise RuntimeError("AGORA_ISSUER must be a bare origin (scheme and host only).")
    return f"{parsed.scheme}://{parsed.netloc}"


def _secret(name: str) -> str:
    """A secret from the environment, or from the file named by <NAME>_FILE (a vault mount). Never from the repo."""
    value = os.environ.get(name, "")
    if value:
        return value.replace("\\n", "\n")  # allow single-line env stores to carry a PEM with literal \n
    path = os.environ.get(f"{name}_FILE", "")
    return Path(path).read_text() if path else ""


AGORA_ISSUER = _issuer(os.environ.get("AGORA_ISSUER", "").strip().rstrip("/"))
_issuer_host = urlparse(AGORA_ISSUER).hostname
if _issuer_host and _issuer_host not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(_issuer_host)

OIDC_TOKEN_SECONDS = int(os.environ.get("OIDC_TOKEN_SECONDS", "300"))  # access and ID tokens: minutes, so revocation is prompt
OIDC_RSA_PRIVATE_KEY = _secret("OIDC_RSA_PRIVATE_KEY")  # generated at deploy time (manage.py generate_oidc_key); `check --deploy` demands it
OIDC_RSA_PRIVATE_KEY_INACTIVE = _secret("OIDC_RSA_PRIVATE_KEY_INACTIVE")  # the retiring key during an overlap rotation
OIDC_CLIENTS_FILE = os.environ.get("OIDC_CLIENTS_FILE", "")  # TOML declaring this stack's clients (see docs/oidc-clients.md)

# The feedback export (#362): the read-only machine endpoint the daily sweep pulls (`GET /feedback/export`).
# Closed (401) unless this bearer token is set. A session does not authorize it. Env/vault only (`render.yaml` `sync: false` on agora-web).
FEEDBACK_EXPORT_TOKEN = os.environ.get("FEEDBACK_EXPORT_TOKEN", "").strip()

# Client intake (#482). The Julia bearer closes POST /client-intake/julia/ when unset.
# The contact URL is an optional http(s) "Talk to us" href; empty omits the link.
# Rates are read at request time. Env/vault only (`render.yaml` `sync: false` on agora-web).
CALENDLY_WEBHOOK_SIGNING_KEY = _secret("CALENDLY_WEBHOOK_SIGNING_KEY").strip()
INTAKE_JULIA_SECRET = _secret("INTAKE_JULIA_SECRET").strip()
INTAKE_CONTACT_URL = os.environ.get("INTAKE_CONTACT_URL", "").strip()
INTAKE_CREATE_MAX = int(os.environ.get("INTAKE_CREATE_MAX", "30"))
INTAKE_CREATE_WINDOW = int(os.environ.get("INTAKE_CREATE_WINDOW", "3600"))
INTAKE_MUTATION_MAX = int(os.environ.get("INTAKE_MUTATION_MAX", "300"))
INTAKE_MUTATION_WINDOW = int(os.environ.get("INTAKE_MUTATION_WINDOW", "600"))
INTAKE_RECORD_MAX = int(os.environ.get("INTAKE_RECORD_MAX", "600"))
INTAKE_JULIA_MAX = int(os.environ.get("INTAKE_JULIA_MAX", "60"))
INTAKE_JULIA_WINDOW = int(os.environ.get("INTAKE_JULIA_WINDOW", "3600"))

# DOT's swappable models, pinned to its own (not swapped): its migrations read these names.
OAUTH2_PROVIDER_APPLICATION_MODEL = "oauth2_provider.Application"
OAUTH2_PROVIDER_ACCESS_TOKEN_MODEL = "oauth2_provider.AccessToken"
OAUTH2_PROVIDER_ID_TOKEN_MODEL = "oauth2_provider.IDToken"
OAUTH2_PROVIDER_GRANT_MODEL = "oauth2_provider.Grant"
OAUTH2_PROVIDER_REFRESH_TOKEN_MODEL = "oauth2_provider.RefreshToken"

OAUTH2_PROVIDER = {
    "OIDC_ENABLED": True,
    "OIDC_ISS_ENDPOINT": AGORA_ISSUER,
    "OIDC_RSA_PRIVATE_KEY": OIDC_RSA_PRIVATE_KEY,
    "OIDC_RSA_PRIVATE_KEYS_INACTIVE": [OIDC_RSA_PRIVATE_KEY_INACTIVE] if OIDC_RSA_PRIVATE_KEY_INACTIVE else [],
    "OAUTH2_VALIDATOR_CLASS": "apps.oidc.validators.AgoraValidator",
    "SCOPES": {
        "openid": "Sign in",
        "profile": "Name",
        "email": "Email address",
        "sync:read": "Read reference data",
    },
    "DEFAULT_SCOPES": ["openid"],
    "PKCE_REQUIRED": True,
    # Every RFC 9700 (OAuth security BCP) gate on except the password grant (below): Agora otherwise uses the authorization-code flow with PKCE,
    # refresh rotation and client credentials, so nothing else legacy is needed. PKCE_METHOD matters most: DOT accepts `plain` otherwise (S0 finding).
    # TOKEN_STORAGE hashes tokens at rest, so a database copy holds no usable token.
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    # The one deliberate exception: RFC 9700 section 2.4 says the password grant MUST NOT be used, and it is ON here by the owner's ruling of
    # Dec 9, 2026 (issue #34): apps present their own login screens and validate the typed credentials against Agora through it. DOT lets only
    # a client REGISTERED with that grant use it (kind "login", apps/oidc/clients.py); every other client, web or sync, is refused it.
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": False,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
    "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
    "COMPLIANT_BCP_RFC9700_REFRESH_TOKEN": True,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_SCHEME": not DEBUG,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING": True,
    "COMPLIANT_BCP_RFC9700_PKCE_REQUIRED": True,
    "ACCESS_TOKEN_EXPIRE_SECONDS": OIDC_TOKEN_SECONDS,
    "ID_TOKEN_EXPIRE_SECONDS": OIDC_TOKEN_SECONDS,
    "REFRESH_TOKEN_EXPIRE_SECONDS": int(os.environ.get("OIDC_REFRESH_SECONDS", str(24 * 3600))),
    "ROTATE_REFRESH_TOKEN": True,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "ALLOWED_REDIRECT_URI_SCHEMES": ["https", "http"] if DEBUG else ["https"],
    "OIDC_RP_INITIATED_LOGOUT_ENABLED": False,
    "OIDC_RESPONSE_TYPES_SUPPORTED": ["code"],  # what discovery advertises: the only flow any client here uses (no hybrid, no implicit)
}

# DOT's warnings about the password grant (see OAUTH2_PROVIDER above) are the known, owner-ruled exception, not findings: the deploy check, and
# a DeprecationWarning plus a log line that DOT emits on every password-grant request while the gate is off (one per sign-in, so unsilenced it
# would bury the log). Nothing else is silenced.
SILENCED_SYSTEM_CHECKS = ["oauth2_provider.W002"]
warnings.filterwarnings("ignore", message="The OAuth 2.0 resource owner password credentials grant", category=DeprecationWarning)
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"password_grant_notice": {"()": "apps.oidc.logfilters.DropPasswordGrantNotice"}},
    "handlers": {
        "collector_console": {"class": "logging.StreamHandler", "level": "INFO", "stream": "ext://sys.stderr"},
    },
    "loggers": {
        "oauth2_provider": {"filters": ["password_grant_notice"]},
        "collector": {"handlers": ["collector_console"], "level": "INFO", "propagate": False},
        "apps.commondata.collector.pollers.godaddy": {
            "handlers": ["collector_console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

# --- Break-glass (suite standard, Dec 7, 2026): separate, unadvertised local login path; narrow scope; every use logged ----
BREAKGLASS_LOGIN_PATH = os.environ.get("BREAKGLASS_LOGIN_PATH", "local-access").strip("/")
BREAKGLASS_ALERT_TO = os.environ.get("BREAKGLASS_ALERT_TO", "").strip()
BREAKGLASS_SESSION_SECONDS = 30 * 60

# --- Transactional email, outbox only (apps.outbox drains it; nothing else sends mail) -------------------------------------
# Agora submits by SMTP to the suite mail relay (relay/, stemcell-agora #62) over the private network: EMAIL_HOST is the relay's
# private address, EMAIL_HOST_USER is the identity "agora" and EMAIL_HOST_PASSWORD is Agora's own generated relay credential. The
# relay alone talks Microsoft Graph; there is no Graph code or Graph secret in this process.
EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend" if DEBUG else "django.core.mail.backends.smtp.EmailBackend"
)
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")  # secret: env/vault only
EMAIL_USE_TLS = _bool("EMAIL_USE_TLS", True)  # the Blueprint sets it off for the relay's private-network listener (no certificate there)
EMAIL_TIMEOUT = int(os.environ.get("EMAIL_TIMEOUT", "90"))  # the relay's Graph call is bounded at about 60 s; never wait forever
DEFAULT_FROM_EMAIL = os.environ.get("EMAIL_FROM", "agora@localhost")  # the deployment's configured sending domain (ruling 4)

# Frozen Moab composer connection. Adapter credentials belong to the collector.
COMPOSER_BASE_URL = os.environ.get("COMPOSER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
COMPOSER_API_KEY = os.environ.get("COMPOSER_API_KEY") or os.environ.get("OPENROUTER_API_KEY", "")
COMPOSER_MODEL = os.environ.get("COMPOSER_MODEL", "")
# Per-integration models are columns on collector_integration (#345), not a second map.
COMPOSER_PROMPT_CACHE = _bool("COMPOSER_PROMPT_CACHE", True)
# A barrier-crossing Analytics query polls the source. That poll's budget is its
# own value. Shed reads stay on moab_ro's statement timeout and the collector
# row's timeout_seconds; neither changes here. This is also not gunicorn's worker
# timeout. Raising the worker timeout would hold a web worker the way #755 describes.
SOURCE_READ_TIMEOUT_SECONDS = int(os.environ.get("SOURCE_READ_TIMEOUT_SECONDS", "90"))
