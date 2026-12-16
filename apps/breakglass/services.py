"""Break-glass: provisioning (CLI only), sign-in, logging and alerting. Scope is Agora's own OIDC configuration and local triage;
nothing here reads or writes users, grants or tenants."""
import logging
import secrets
import time

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from apps.core import throttle
from apps.outbox import services as outbox

from .models import BreakGlassAccount, BreakGlassEvent

log = logging.getLogger("agora.breakglass")
SESSION_KEY = "breakglass"
_DUMMY = make_password("unused")  # equalises timing for an unknown username


class BreakGlassError(ValueError):
    pass


def _ua(request) -> str:
    return request.META.get("HTTP_USER_AGENT", "")[:200]


def record(kind: str, request=None, **detail) -> BreakGlassEvent:
    return BreakGlassEvent.objects.create(kind=kind, ip=throttle.client_ip(request) if request else "", user_agent=_ua(request) if request else "", detail=detail)


def alert(subject: str, body: str) -> None:
    """Log (always) and email (when BREAKGLASS_ALERT_TO is set, through the outbox like all mail)."""
    log.warning("BREAK-GLASS %s: %s", subject, body)
    if settings.BREAKGLASS_ALERT_TO:
        outbox.enqueue(settings.BREAKGLASS_ALERT_TO, f"[Agora break-glass] {subject}", body, kind="breakglass")


def generate_password() -> str:
    return secrets.token_urlsafe(32)


# --- provisioning: command line only ---------------------------------------------------------------------------------------------
@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def provision(password: str) -> BreakGlassAccount:
    if BreakGlassAccount.objects.exists():
        raise BreakGlassError("The break-glass account already exists. Use rotate_breakglass to change its password.")
    if len(password) < 20:
        raise BreakGlassError("The break-glass password must be a generated secret of at least 20 characters.")
    account = BreakGlassAccount.objects.create(password=make_password(password))
    record("provision")
    return account


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def rotate(password: str) -> BreakGlassAccount:
    account = BreakGlassAccount.objects.select_for_update().first()
    if account is None:
        raise BreakGlassError("There is no break-glass account; run provision_breakglass first.")
    if len(password) < 20:
        raise BreakGlassError("The break-glass password must be a generated secret of at least 20 characters.")
    account.password = make_password(password)
    account.rotation_required = False
    account.last_rotated_at = timezone.now()
    account.save(update_fields=["password", "rotation_required", "last_rotated_at"])
    record("rotate")
    return account


def status() -> dict:
    account = BreakGlassAccount.objects.first()
    return {
        "provisioned": account is not None,
        "rotation_required": bool(account and account.rotation_required),
        "last_used_at": account.last_used_at if account else None,
        "last_rotated_at": account.last_rotated_at if account else None,
    }


# --- sign-in --------------------------------------------------------------------------------------------------------------------
def authenticate(request, username: str, password: str):
    """Returns the account on success. Every outcome is logged; the caller shows one generic failure message for all refusals."""
    ip = throttle.client_ip(request)
    key = (username or "").strip().lower()
    if throttle.is_blocked("breakglass", key, ip):
        record("login.blocked", request)
        return None
    account = BreakGlassAccount.objects.filter(username=key).first()
    ok = check_password(password or "", account.password if account else _DUMMY)
    if not (account and ok):
        throttle.record_failure("breakglass", key, ip)
        record("login.failure", request)
        if throttle.is_blocked("breakglass", key, ip):
            alert("sign-in locked out", f"Repeated failed break-glass sign-ins from {ip}.")
        return None
    if account.rotation_required:
        record("login.refused_rotation_pending", request)
        alert("correct password refused", f"The break-glass password was used correctly from {ip} but it is awaiting rotation, so the sign-in was refused.")
        return None
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        account.rotation_required = True
        account.last_used_at = timezone.now()
        account.save(update_fields=["rotation_required", "last_used_at"])
        record("login.success", request)
    throttle.clear("breakglass", key)
    alert("USED", f"The break-glass account signed in from {ip}. Its password must now be rotated (manage.py rotate_breakglass).")
    return account


def start_session(request, account) -> None:
    request.session.cycle_key()
    request.session[SESSION_KEY] = {"id": account.pk, "at": int(time.time())}


def active_session(request) -> bool:
    marker = request.session.get(SESSION_KEY)
    if not marker:
        return False
    if time.time() - marker["at"] > settings.BREAKGLASS_SESSION_SECONDS:
        request.session.pop(SESSION_KEY, None)
        return False
    return True


def end_session(request) -> None:
    if request.session.pop(SESSION_KEY, None):
        record("logout", request)
