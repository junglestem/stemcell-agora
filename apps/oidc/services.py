"""The OIDC issuer's seam: client administration (for the break-glass repair console and the deploy commands), token revocation, the
feed's position and epoch, and a triage report. Identity data is never written here."""
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connections, transaction
from django.db.models import Max
from django.utils import timezone
from oauth2_provider.models import AccessToken, Grant, RefreshToken, get_application_model

from . import clients as clients_mod
from .clients import ClientConfigError  # noqa: F401  (re-exported)
from .models import ClientProfile, FeedChange, FeedState


# --- token revocation (called on user deactivation) ----------------------------------------------------------------------------
def revoke_user_tokens(user_id) -> None:
    """DOT does not check is_active on refresh: revoke every refresh token, delete access tokens and unspent authorization codes."""
    for rt in RefreshToken.objects.filter(user_id=user_id, revoked__isnull=True):
        rt.revoke()
    AccessToken.objects.filter(user_id=user_id).delete()
    Grant.objects.filter(user_id=user_id).delete()


# --- the feed -------------------------------------------------------------------------------------------------------------------
def feed_head() -> int:
    return FeedChange.objects.aggregate(m=Max("seq"))["m"] or 0


def feed_epoch():
    return FeedState.objects.get_or_create(pk=1)[0].epoch


def new_feed_epoch():
    """Start a new feed history: every client cache discards what it holds and re-pulls from zero on its next pull."""
    state = FeedState.objects.get_or_create(pk=1)[0]
    state.epoch = uuid.uuid4()
    state.save(update_fields=["epoch"])
    return state.epoch


def resync_feed() -> int:
    """Re-announce every user, tenant and node (a new position each). Safe any time; use after a bulk repair. After a RESTORE from
    backup, also start a new epoch (`resync_feed --new-epoch`): a cache can hold rows the restored database never had."""
    with connections[settings.AGORA_DB_ALIAS].cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM (SELECT agora_feed_touch('tenant', id) FROM tenancy_tenant "
            "UNION ALL SELECT agora_feed_touch('node', id) FROM tenancy_orgnode "
            "UNION ALL SELECT agora_feed_touch('user', id) FROM accounts_user) t"
        )
        return cur.fetchone()[0]


# --- clients --------------------------------------------------------------------------------------------------------------------
def list_clients() -> list[dict]:
    rows = []
    for p in ClientProfile.objects.select_related("application").order_by("application__name"):
        app = p.application
        rows.append({
            "client_id": app.client_id, "name": app.name, "kind": p.kind, "audience": p.audience, "scopes": p.scopes.split(),
            "redirect_uris": app.redirect_uris.split(), "created": app.created, "grant": app.authorization_grant_type,
        })
    return rows


def sync_declared(*, vault_only: bool = False) -> list:
    """Apply the declaration file (`manage.py sync_oidc_clients`, run on deploy)."""
    return clients_mod.apply(clients_mod.declared(), vault_only=vault_only)


def _app(client_id):
    app = get_application_model().objects.filter(client_id=client_id).first()
    if app is None:
        raise ClientConfigError("No such client.")
    return app


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def rotate_client_secret(client_id: str) -> str:
    """New secret, returned once as plaintext; the stored value is a hash. Existing access tokens keep working until they expire."""
    app = _app(client_id)
    secret = clients_mod.new_secret()
    app.client_secret = secret
    app.save()
    return secret


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_redirect_uris(client_id: str, uris: list[str]) -> list[str]:
    """Repair a web client's redirect URIs. DOT validates scheme and shape (https only outside DEBUG)."""
    app = _app(client_id)
    if app.authorization_grant_type != app.GRANT_AUTHORIZATION_CODE:
        raise ClientConfigError("Only web clients have redirect URIs.")
    uris = [u.strip() for u in uris if u.strip()]
    if not uris:
        raise ClientConfigError("A web client needs at least one redirect URI.")
    app.redirect_uris = " ".join(uris)
    try:
        app.full_clean()
    except ValidationError as exc:
        raise ClientConfigError("; ".join(exc.messages)) from exc
    app.save(update_fields=["redirect_uris", "updated"])
    return uris


# --- triage ---------------------------------------------------------------------------------------------------------------------
def triage() -> dict:
    """Local triage facts for the break-glass console: what an operator needs to tell a broken SSO from a broken everything-else.
    Counts and booleans only; no identity data."""
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    key_ok = False
    try:
        key_ok = bool(settings.OIDC_RSA_PRIVATE_KEY) and getattr(load_pem_private_key(settings.OIDC_RSA_PRIVATE_KEY.encode(), password=None), "key_size", 0) >= 2048
    except (ValueError, TypeError):
        pass
    try:
        declared_ids = {d.id for d in clients_mod.declared()}
        declaration_error = ""
    except (ClientConfigError, OSError, ValueError) as exc:
        declared_ids, declaration_error = set(), str(exc)
    registered = {c["client_id"] for c in list_clients()}
    with connections[settings.AGORA_DB_ALIAS].cursor() as cur:
        cur.execute("SELECT 1")
    return {
        "now": timezone.now(), "issuer": settings.AGORA_ISSUER, "database": "reachable",
        "signing_key_valid": key_ok, "inactive_key_published": bool(settings.OIDC_RSA_PRIVATE_KEY_INACTIVE),
        "token_seconds": settings.OIDC_TOKEN_SECONDS, "clients_registered": len(registered),
        "clients_declared_missing": sorted(declared_ids - registered), "clients_undeclared": sorted(registered - declared_ids),
        "declaration_error": declaration_error, "feed_head": feed_head(),
    }
