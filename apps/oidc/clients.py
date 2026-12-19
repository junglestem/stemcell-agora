"""Client declarations: this stack's OIDC clients live in a TOML file (OIDC_CLIENTS_FILE), applied by `manage.py sync_oidc_clients`.

The file holds no secret. A client secret is generated when the client is first created and shown once (for the vault), or taken
from the environment variable OIDC_CLIENT_SECRET_<ID> (id upper-cased, `-` becomes `_`) when the deployment supplies it. An existing
client's secret is only changed by an explicit rotation (break-glass console or --rotate), never by re-running the sync.
"""
import os
import re
import secrets
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from oauth2_provider.models import get_application_model

from apps.access import services as access

from .models import ClientProfile

ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,40}")
# A redirect URI is a real origin and path. DOT accepts anything URL-shaped, including an unfilled `<stack>` placeholder from the example file.
URI_RE = re.compile(r"https?://[A-Za-z0-9]([A-Za-z0-9.\-]*[A-Za-z0-9])?(:\d+)?(/[^\s<>{}]*)?")
DEFAULT_SCOPES = {
    ClientProfile.WEB: ["openid", "profile", "email"],
    ClientProfile.SYNC: ["sync:read"],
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
        # A deployed declaration may still contain the retired identity clients.
        if kind == ClientProfile.SYNC and cid in {"moab-sync", "canopy-sync"}:
            continue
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
        allowed = {"sync:read"} if kind == ClientProfile.SYNC else IDENTITY_SCOPES
        if not scopes or not set(scopes) <= allowed:
            raise ClientConfigError(f"{cid}: scopes for a {kind} client must be within {sorted(allowed)}")
        out.append(Declared(cid, raw.get("name", cid), kind, audience, uris, scopes))
    return out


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
        ClientProfile.objects.update_or_create(application=app, defaults={"kind": d.kind, "audience": d.audience, "scopes": " ".join(d.scopes)})
        results.append(Applied(d.id, created, plaintext if created and not os.environ.get(secret_env_name(d.id)) else None))
    return results
