"""Accounts' seam: reads, the sign-in flow, and policy-free write primitives.

The primitives (create_user, set_active, rename, add_membership, end_membership) carry no authorization and write no audit
row. They are called only by `apps.access.services` (the single policy path) and by the bootstrap command; a test enforces
that. Everything else here (authentication, login, set-password) is safe for any caller.
"""
import hashlib
import hmac
import secrets
from datetime import timedelta
from math import ceil

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login as django_login, logout as django_logout
from django.contrib.auth import password_validation
from django.contrib.auth.tokens import default_token_generator
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.encoding import force_bytes

from apps.core import throttle
from apps.core.signals import user_deactivated
from apps.outbox import services as outbox

from .models import Membership, ResetCode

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
@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_user(email: str, name: str, password: str | None = None):
    email = normalize_email(email)
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise AccountsError("A name is required (200 characters at most).")
    if User.objects.filter(email=email).exists():
        raise AccountsError("A user with that email already exists.")
    return User.objects.create_user(email, name, password)


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_active(user, active: bool):
    """Deactivate or reactivate. Deactivation announces itself so token stores can revoke (apps.oidc listens)."""
    changed = user.is_active != active
    user.is_active = active
    user.save(update_fields=["is_active"])
    if changed and not active:
        user_deactivated.send(sender=User, user_id=str(user.pk))
    return user


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def rename(user, name: str):
    """Pseudonymization (ruling 6) is just this: the display name changes, the id (sub) and every record link stay."""
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise AccountsError("A name is required (200 characters at most).")
    user.name = name
    user.save(update_fields=["name"])
    return user


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def add_membership(user, tenant) -> Membership:
    membership, created = Membership.objects.get_or_create(user=user, tenant=tenant)
    if not created and not membership.is_active:
        membership.is_active, membership.ended_at = True, None
        membership.save(update_fields=["is_active", "ended_at"])
    return membership


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def end_membership(user, tenant) -> Membership | None:
    membership = Membership.objects.filter(user=user, tenant=tenant, is_active=True).first()
    if membership:
        membership.is_active, membership.ended_at = False, timezone.now()
        membership.save(update_fields=["is_active", "ended_at"])
    return membership


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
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


def session_seconds_remaining(request):
    """Return the deadline from the existing Django session row."""
    expiry = Session.objects.filter(session_key=request.session.session_key).values_list("expire_date", flat=True).first()
    return max(0, ceil((expiry - timezone.now()).total_seconds())) if expiry else 0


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


# --- password reset for an app's login screen (docs/consumer-contract.md section 9) ---------------------------------------
# The same lifecycle as the browser flow above (Agora alone changes the password), driven from an app's own screen: Agora mails a short
# code instead of a link, because the person finishes on the app's screen and Agora renders nothing for it. The caller (apps.oidc) has
# authenticated the registered login client; this seam owns the code, its limits and the mail.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I: it is read off an email and typed
CODE_LENGTH = 8  # 32**8 = 2**40 combinations, behind a 5-guess cap per code and the per-account throttle
THROTTLE_REQUEST = "reset-code-request"
THROTTLE_GUESS = "reset-code-guess"


class ResetCodeInvalid(AccountsError):
    """The code is wrong, expired, spent or not this account's: one answer, never which."""


class PasswordRejected(AccountsError):
    def __init__(self, messages: list[str]):
        super().__init__("; ".join(messages))
        self.messages = messages


def _lock_account(user):
    """The account row, locked until the surrounding transaction ends. Same shape as tenancy.lock_tenant: take the shared
    parent row before any child row is locked or written, and read it after the lock so a caller that waited sees what the
    transaction ahead of it committed. Issue, check and complete all serialize here, so two requests cannot each insert a
    code the other's void missed, and two completions cannot each hold a different code row and then wait on each other.
    Needs a transaction (it raises outside one)."""
    return User.objects.select_for_update().get(pk=user.pk)


def _normalize_code(code: str) -> str:
    return "".join(c for c in (code or "").upper() if c.isalnum())


def _code_hash(user, audience: str, code: str) -> str:
    key = settings.SECRET_KEY.encode()
    return hmac.new(key, f"reset-code:{user.pk}:{audience}:{_normalize_code(code)}".encode(), hashlib.sha256).hexdigest()


def _live_codes(user, audience: str):
    return ResetCode.objects.filter(user=user, audience=audience, used_at__isnull=True, expires_at__gt=timezone.now(), attempts__lt=settings.RESET_CODE_MAX_ATTEMPTS)


def request_reset_code(email: str, *, audience: str, app_name: str, entitled) -> None:
    """Mail a reset code to the account, if there is one that may use this app. Always returns normally and does the same visible work whether or
    not the address is known, the account is active, or `entitled(user)` (the caller's "holds a role in this audience") is true. Throttled per
    account only (the caller is the app's server, whose address says nothing about the person; the app throttles by their address) and every
    request counts; a throttled request is silently dropped."""
    email = (email or "").strip().lower()
    if throttle.is_blocked(THROTTLE_REQUEST, email, None):
        return
    throttle.record_failure(THROTTLE_REQUEST, email, None)
    user = get_by_email(email)
    if user is None or not user.is_active or not entitled(user):
        return
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        user = _lock_account(user)  # before the void and the insert, so a second request cannot insert a code this one does not void
        ResetCode.objects.filter(user=user, audience=audience, used_at__isnull=True).update(used_at=timezone.now())  # a new code voids the old ones
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        ResetCode.objects.create(user=user, audience=audience, code_hash=_code_hash(user, audience, code), expires_at=timezone.now() + timedelta(minutes=settings.RESET_CODE_MINUTES))
        shown = f"{code[:4]}-{code[4:]}"
        outbox.enqueue(
            user.email,
            f"Your {app_name} password reset code",
            f"Hello {user.name},\n\nSomeone (hopefully you) asked to reset your {app_name} password.\n"
            f"Your reset code is:\n\n    {shown}\n\n"
            f"Enter it on the {app_name} sign-in screen, with the new password you want. It works once and expires in {settings.RESET_CODE_MINUTES} minutes.\n\n"
            "If this was not you, ignore this message; your password has not changed.\n",
            kind="reset-code",
        )


def _verify_code(email: str, audience: str, code: str, entitled):
    """Inside the caller's transaction: (user, locked code row) when `code` matches this account's newest live code, else None. The account row
    is locked before the code row. A wrong guess is counted against the account's throttle and against that code, and a blocked account gets None
    even for the right code (and is not counted again), so nothing leaks. The caller must raise ResetCodeInvalid for None only AFTER its
    transaction ends, or the count rolls back."""
    email = (email or "").strip().lower()
    if throttle.is_blocked(THROTTLE_GUESS, email, None):
        return None
    user = get_by_email(email)
    candidate = _code_hash(user or User(), audience, code)  # an unknown account does the same work
    row = None
    if user is not None and user.is_active and entitled(user):
        user = _lock_account(user)  # before the code row, so two completions cannot each hold a different code
        row = _live_codes(user, audience).select_for_update().order_by("-id").first()
    if row is not None and hmac.compare_digest(row.code_hash, candidate):
        return user, row
    throttle.record_failure(THROTTLE_GUESS, email, None)
    if row is not None:
        ResetCode.objects.filter(pk=row.pk).update(attempts=F("attempts") + 1)
    return None


def check_reset_code(email: str, *, audience: str, code: str, entitled) -> None:
    """Is this (email, code) a live pair for this app? Does not spend the code. Raises ResetCodeInvalid otherwise."""
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        found = _verify_code(email, audience, code, entitled)
    if found is None:
        raise ResetCodeInvalid("invalid")


def complete_reset(email: str, *, audience: str, code: str, new_password: str, entitled) -> None:
    """Spend the code and set the password (Django's validators, the same ones as the browser flow). Raises ResetCodeInvalid for any code
    problem, PasswordRejected (with the validator's messages) when the password is not acceptable, in which case the code is NOT spent: the
    person has proven the mailbox and may try another password."""
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        found = _verify_code(email, audience, code, entitled)
        if found is not None:
            user, _row = found
            try:
                password_validation.validate_password(new_password, user)
            except ValidationError as exc:
                raise PasswordRejected(list(exc.messages)) from exc
            set_password(user, new_password)
            ResetCode.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())  # this app's and every other app's: the old credential is gone
            for scope in (THROTTLE_GUESS, "login", "backchannel"):
                throttle.clear(scope, user.email)  # someone who has just proved the mailbox is not locked out by their own earlier typos
    if found is None:
        raise ResetCodeInvalid("invalid")
