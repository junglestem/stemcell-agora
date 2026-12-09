"""Login throttle without Redis: failed attempts are rows, counted inside a sliding window.

Two keys per attempt (the account and the client address) so neither one account nor one address can be hammered.
The refusal is uniform: callers must not reveal which key tripped, and a blocked caller learns nothing about whether
the credentials were right.
"""
import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import LoginAttempt


def client_ip(request) -> str:
    """The client address. Behind the host's proxy the rightmost X-Forwarded-For entry is the one the proxy appended;
    anything to its left is client-supplied and forgeable."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded and not settings.DEBUG:
        return forwarded.split(",")[-1].strip()[:64]
    return request.META.get("REMOTE_ADDR", "")[:64]


def _hash(kind: str, value: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"{kind}:{value.strip().lower()}".encode(), hashlib.sha256).hexdigest()


def _keys(email: str, ip: str | None) -> list[str]:
    """`ip=None` means "no address key": a back-channel caller is an app's server, so its address is the same for every user of that app
    and would lock them all out together. The per-account key still holds; the app throttles by the real client address itself."""
    keys = [_hash("email", email or "")]
    if ip is not None:
        keys.append(_hash("ip", ip))
    return keys


def is_blocked(scope: str, email: str, ip: str | None) -> bool:
    since = timezone.now() - timedelta(seconds=settings.LOGIN_THROTTLE_WINDOW_SECONDS)
    for key in _keys(email, ip):
        if LoginAttempt.objects.filter(scope=scope, key_hash=key, at__gte=since).count() >= settings.LOGIN_THROTTLE_MAX_FAILURES:
            return True
    return False


def record_failure(scope: str, email: str, ip: str | None) -> None:
    now = timezone.now()
    LoginAttempt.objects.bulk_create([LoginAttempt(scope=scope, key_hash=k) for k in _keys(email, ip)])
    # housekeeping: nothing older than four windows can matter
    LoginAttempt.objects.filter(at__lt=now - timedelta(seconds=settings.LOGIN_THROTTLE_WINDOW_SECONDS * 4)).delete()


def clear(scope: str, email: str) -> None:
    """A successful sign-in clears that account's failures (not the address's: one good login must not launder a spray)."""
    LoginAttempt.objects.filter(scope=scope, key_hash=_hash("email", email or "")).delete()
