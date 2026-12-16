"""Client declarations: this stack's OIDC clients live in a TOML file (OIDC_CLIENTS_FILE), applied by `manage.py sync_oidc_clients`.

The file holds no secret. A client secret is generated when the client is first created and shown once (for the vault), or taken
from the environment variable OIDC_CLIENT_SECRET_<ID> (id upper-cased, `-` becomes `_`) when the deployment supplies it. An existing
client's secret is only changed by an explicit rotation (break-glass console or --rotate), never by re-running the sync.
"""
import ipaddress
import os
import re
import secrets
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from oauth2_provider.models import get_application_model

from apps.access import services as access

from .models import ClientProfile, PushEndpoint

ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,40}")
# A redirect URI is a real origin and path. DOT accepts anything URL-shaped, including an unfilled `<stack>` placeholder from the example file.
URI_RE = re.compile(r"https?://[A-Za-z0-9]([A-Za-z0-9.\-]*[A-Za-z0-9])?(:\d+)?(/[^\s<>{}]*)?")
# A push endpoint is where password hashes may be sent, so it is narrower than a redirect URI: https only, a DNS name under the stack's own
# domain (never an address, never localhost), a plain path, no credentials, query or fragment.
PUSH_URL_RE = re.compile(r"https://[A-Za-z0-9]([A-Za-z0-9.\-]*[A-Za-z0-9])?(:\d+)?(/[^\s<>{}?#]*)?")
DEFAULT_SCOPES = {
    ClientProfile.WEB: ["openid", "profile", "email"],
    ClientProfile.SYNC: ["sync:read", "sync:credentials"],
    ClientProfile.LOGIN: ["openid", "profile", "email"],
}
IDENTITY_SCOPES = {"openid", "profile", "email"}


# One grant type per client, fixed by its kind (DOT's `allows_grant_type` is what keeps a login client off the code flow and a web client
# off the password grant). Looked up on the model class so the strings stay DOT's own.
GRANT_BY_KIND = {
    ClientProfile.WEB: lambda app: app.GRANT_AUTHORIZATION_CODE,
    ClientProfile.SYNC: lambda app: app.GRANT_CLIENT_CREDENTIALS,
    ClientProfile.LOGIN: lambda app: app.GRANT_PASSWORD,
}


class ClientConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Declared:
    id: str
    name: str
    kind: str
    audience: str
    redirect_uris: tuple = ()
    scopes: tuple = field(default_factory=tuple)
    push_url: str = ""  # sync clients only: where Agora pushes identity changes (docs/sync-push.md); empty means pull only


def parse(text: str) -> list[Declared]:
    data = tomllib.loads(text)
    out, seen = [], set()
    for raw in data.get("clients", []):
        cid = raw.get("id", "")
        if not ID_RE.fullmatch(cid) or cid in seen:
            raise ClientConfigError(f"client id {cid!r} is invalid or repeated")
        seen.add(cid)
        kind = raw.get("kind")
        if kind not in DEFAULT_SCOPES:
            raise ClientConfigError(f"{cid}: kind must be 'web', 'sync' or 'login'")
        audience = raw.get("audience")
        if audience not in access.audiences():
            raise ClientConfigError(f"{cid}: audience must be a catalog module with audience = true, got {audience!r}")
        uris = tuple(raw.get("redirect_uris", ()))
        for uri in uris:
            if not URI_RE.fullmatch(uri):
                raise ClientConfigError(f"{cid}: redirect URI {uri!r} is not a plain http(s) origin and path (an unfilled placeholder?)")
        if kind == ClientProfile.WEB and not uris:
            raise ClientConfigError(f"{cid}: a web client needs redirect_uris")
        if kind != ClientProfile.WEB and uris:
            raise ClientConfigError(f"{cid}: a {kind} client takes no redirect_uris")
        scopes = tuple(raw.get("scopes", DEFAULT_SCOPES[kind]))
        allowed = {"sync:read", "sync:credentials"} if kind == ClientProfile.SYNC else IDENTITY_SCOPES
        if not scopes or not set(scopes) <= allowed:
            raise ClientConfigError(f"{cid}: scopes for a {kind} client must be within {sorted(allowed)}")
        push_url = raw.get("push_url", "")
        if push_url:
            _check_push_url(cid, kind, scopes, push_url)
        out.append(Declared(cid, raw.get("name", cid), kind, audience, uris, scopes, push_url))
    return out


def _check_push_url(cid: str, kind: str, scopes: tuple, url: str) -> None:
    if kind != ClientProfile.SYNC:
        raise ClientConfigError(f"{cid}: push_url belongs on a sync client")
    if "sync:read" not in scopes:
        raise ClientConfigError(f"{cid}: a push subscription needs the sync:read scope")
    if not isinstance(url, str):
        raise ClientConfigError(f"{cid}: push_url must be a string")
    host = urlparse(url).hostname or ""
    try:
        ipaddress.ip_address(host.strip("[]"))
        is_address = True
    except ValueError:
        is_address = False
    if not PUSH_URL_RE.fullmatch(url) or len(url) > 300 or is_address or "@" in url:
        raise ClientConfigError(f"{cid}: push_url {url!r} must be a plain https URL on a DNS name (an unfilled placeholder, an address or a query?)")
    if not host.endswith(settings.ISSUER_DOMAIN) or host == settings.ISSUER_DOMAIN.lstrip("."):
        raise ClientConfigError(f"{cid}: push_url host must be under {settings.ISSUER_DOMAIN}: identity data is never pushed outside the stack's own domain")


def declared() -> list[Declared]:
    path = settings.OIDC_CLIENTS_FILE
    return parse(Path(path).read_text()) if path else []


def secret_env_name(client_id: str) -> str:
    return "OIDC_CLIENT_SECRET_" + client_id.upper().replace("-", "_")


@dataclass
class Applied:
    client_id: str
    created: bool
    secret: str | None  # plaintext, only when it was generated now; None otherwise (the vault already has it)


def new_secret() -> str:
    return secrets.token_urlsafe(48)


def _apply_endpoint(profile: ClientProfile, push_url: str) -> None:
    """The declaration is the only source of a subscription. A changed URL keeps the delivery state (`acked_seq` is the consumer's own cursor, so
    it stays true); a dropped `push_url` switches the subscription off rather than deleting its history."""
    sub = PushEndpoint.objects.filter(profile=profile).first()
    if push_url and sub is None:
        PushEndpoint.objects.create(profile=profile, url=push_url)
    elif push_url and (sub.url, sub.enabled) != (push_url, True):
        sub.url, sub.enabled, sub.failures, sub.last_error = push_url, True, 0, ""
        sub.next_attempt_at = timezone.now()
        sub.save(update_fields=["url", "enabled", "failures", "last_error", "next_attempt_at"])
    elif not push_url and sub is not None and sub.enabled:
        sub.enabled = False
        sub.save(update_fields=["enabled"])


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def apply(clients: list[Declared], *, vault_only: bool = False) -> list[Applied]:
    """Create or update each declared client. Never rotates an existing secret.

    `vault_only` (deploy hooks, whose logs are retained): a new client must have its secret supplied in the environment; the sync
    refuses to generate one, so a secret is never printed into a log. Nothing is applied if any client is refused."""
    Application = get_application_model()
    results = []
    for d in clients:
        app = Application.objects.filter(client_id=d.id).first()
        created = app is None
        plaintext = None
        if created:
            if vault_only and not os.environ.get(secret_env_name(d.id)):
                raise ClientConfigError(f"{d.id}: new client, but {secret_env_name(d.id)} is not set (vault-only mode never generates a secret)")
            plaintext = os.environ.get(secret_env_name(d.id)) or new_secret()
            app = Application(client_id=d.id, client_secret=plaintext)
        app.name = d.name
        app.client_type = Application.CLIENT_CONFIDENTIAL
        app.authorization_grant_type = GRANT_BY_KIND[d.kind](Application)
        app.redirect_uris = " ".join(d.redirect_uris)
        app.skip_authorization = True  # first-party suite apps: no consent screen
        app.algorithm = Application.RS256_ALGORITHM
        try:
            app.full_clean()
        except ValidationError as exc:
            raise ClientConfigError(f"{d.id}: {'; '.join(exc.messages)}") from exc
        app.save()
        profile, _ = ClientProfile.objects.update_or_create(application=app, defaults={"kind": d.kind, "audience": d.audience, "scopes": " ".join(d.scopes)})
        _apply_endpoint(profile, d.push_url)
        results.append(Applied(d.id, created, plaintext if created and not os.environ.get(secret_env_name(d.id)) else None))
    return results
