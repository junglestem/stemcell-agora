"""Accounts' seam: reads, the sign-in flow, and policy-free write primitives.

The primitives (create_user, set_active, rename, add_membership, end_membership) carry no authorization and write no audit
row. They are called only by `apps.access.services` (the single policy path) and by the bootstrap command; a test enforces
that. Everything else here (authentication, login, set-password) is safe for any caller.
"""
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login as django_login, logout as django_logout
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.encoding import force_bytes

from apps.core import throttle
from apps.core.signals import user_deactivated
from apps.outbox import services as outbox

from .models import Membership

User = get_user_model()


class AccountsError(ValueError):
    pass


# --- reads ----------------------------------------------------------------------------------------------------------------
def normalize_email(email: str) -> str:
    email = (email or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise AccountsError("That is not a valid email address.") from exc
    return email


def get_user(pk):
    try:
        return User.objects.filter(pk=pk).first()
    except (ValidationError, ValueError):
        return None


def get_by_email(email: str):
    return User.objects.filter(email=(email or "").strip().lower()).first()


def users_by_ids(ids) -> dict:
    return {u.pk: u for u in User.objects.filter(pk__in=list(ids))}


def get_membership(user, tenant) -> Membership | None:
    return Membership.objects.filter(user=user, tenant=tenant).first()


def has_active_membership(user, tenant) -> bool:
    return Membership.objects.filter(user=user, tenant=tenant, is_active=True).exists()


def active_tenant_ids(user) -> list:
    return list(Membership.objects.filter(user=user, is_active=True, tenant__is_active=True).values_list("tenant_id", flat=True))


def members_of(tenant, *, active_only: bool = False) -> list[Membership]:
    qs = Membership.objects.filter(tenant=tenant).select_related("user").order_by("user__name", "user__email")
    return list(qs.filter(is_active=True) if active_only else qs)


def memberships_of(user) -> list[Membership]:
    return list(Membership.objects.filter(user=user).select_related("tenant").order_by("tenant__name"))


def active_memberships() -> list[tuple]:
    """(user_id, tenant_id) for every active membership: the feed and the claims builder load this once."""
    return list(Membership.objects.filter(is_active=True).values_list("user_id", "tenant_id"))


# --- primitive writes (policy-free) ---------------------------------------------------------------------------------------
@transaction.atomic
def create_user(email: str, name: str, password: str | None = None):
    email = normalize_email(email)
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise AccountsError("A name is required (200 characters at most).")
    if User.objects.filter(email=email).exists():
        raise AccountsError("A user with that email already exists.")
    return User.objects.create_user(email, name, password)


@transaction.atomic
def set_active(user, active: bool):
    """Deactivate or reactivate. Deactivation announces itself so token stores can revoke (apps.oidc listens)."""
    changed = user.is_active != active
    user.is_active = active
    user.save(update_fields=["is_active"])
    if changed and not active:
        user_deactivated.send(sender=User, user_id=str(user.pk))
    return user


@transaction.atomic
def rename(user, name: str):
    """Pseudonymization (ruling 6) is just this: the display name changes, the id (sub) and every record link stay."""
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise AccountsError("A name is required (200 characters at most).")
    user.name = name
    user.save(update_fields=["name"])
    return user


@transaction.atomic
def add_membership(user, tenant) -> Membership:
    membership, created = Membership.objects.get_or_create(user=user, tenant=tenant)
    if not created and not membership.is_active:
        membership.is_active, membership.ended_at = True, None
        membership.save(update_fields=["is_active", "ended_at"])
    return membership


@transaction.atomic
def end_membership(user, tenant) -> Membership | None:
    membership = Membership.objects.filter(user=user, tenant=tenant, is_active=True).first()
    if membership:
        membership.is_active, membership.ended_at = False, timezone.now()
        membership.save(update_fields=["is_active", "ended_at"])
    return membership


@transaction.atomic
def set_password(user, raw_password: str):
    user.set_password(raw_password)
    user.save(update_fields=["password"])
    return user


# --- sign-in --------------------------------------------------------------------------------------------------------------
def authenticate_password(request, email: str, password: str):
    """Throttled password check. Returns the user, or None. A blocked caller gets None whether or not the password was right
    (and the blocked attempt is not counted again), so the throttle leaks nothing."""
    return _throttled_authenticate(request, "login", throttle.client_ip(request), email, password)


def authenticate_backchannel(email: str, password: str):
    """The same check for an app's login screen validating credentials against Agora (the OAuth password grant, apps/oidc). Its own throttle
    scope, so failures typed into an app's screen and into Agora's own do not lock each other out, and keyed by account only: the caller
    is the app's server, whose address says nothing about the person typing (the app throttles by their address)."""
    return _throttled_authenticate(None, "backchannel", None, email, password)


def _throttled_authenticate(request, scope: str, ip: str | None, email: str, password: str):
    if throttle.is_blocked(scope, email, ip):
        return None
    user = authenticate(request, email=email, password=password)
    if user is None:
        throttle.record_failure(scope, email, ip)
        return None
    throttle.clear(scope, email)
    return user


def login(request, user):
    django_login(request, user, backend="apps.accounts.backends.EmailBackend")  # cycles the session key (no fixation)


def logout(request):
    django_logout(request)


# --- invite and reset emails (outbox only) -------------------------------------------------------------------------------
def _absolute(path: str) -> str:
    return settings.AGORA_ISSUER.rstrip("/") + path


def set_password_url(user) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    return _absolute(reverse("accounts:set_password", args=[uid, default_token_generator.make_token(user)]))


def send_invite_email(user, tenant_name: str, inviter_name: str = "") -> None:
    """Queue the invitation: a link to choose a password. Single use (the token binds the current password hash)."""
    who = f"{inviter_name} has" if inviter_name else "You have been"
    outbox.enqueue(
        user.email,
        f"Your Agora account for {tenant_name}",
        f"Hello {user.name},\n\n{who} invited you to {tenant_name} on Agora.\n\n"
        f"Choose your password here (the link works once and expires in three days):\n{set_password_url(user)}\n",
        kind="invite",
    )


def send_added_notice(user, tenant_name: str) -> None:
    """An existing user was added to another tenant: tell them, with no link and no new credential."""
    outbox.enqueue(
        user.email,
        f"You were added to {tenant_name} on Agora",
        f"Hello {user.name},\n\nYou now have access to {tenant_name} on Agora with your existing account.\nSign in at {_absolute('/')}.\n",
        kind="added",
    )


def send_reset_email(user) -> None:
    outbox.enqueue(
        user.email,
        "Reset your Agora password",
        f"Hello {user.name},\n\nSomeone (hopefully you) asked to reset your Agora password.\n"
        f"Choose a new one here (the link works once and expires in three days):\n{set_password_url(user)}\n\n"
        "If this was not you, ignore this message.\n",
        kind="reset",
    )


def request_password_reset(request, email: str) -> None:
    """Always returns normally and does the same visible work whether or not the address is known (the caller shows one
    fixed message). Throttled like sign-in, counting every request."""
    ip = throttle.client_ip(request)
    if throttle.is_blocked("reset", email, ip):
        return
    throttle.record_failure("reset", email, ip)
    user = get_by_email(email)
    if user is not None and user.is_active:
        send_reset_email(user)


def user_from_token(uidb64: str, token: str):
    try:
        user = User.objects.filter(pk=urlsafe_base64_decode(uidb64).decode()).first()
    except (ValueError, ValidationError, UnicodeDecodeError):
        return None
    if user is None or not user.is_active or not default_token_generator.check_token(user, token):
        return None
    return user
