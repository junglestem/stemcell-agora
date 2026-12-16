"""Push-on-change: delivery of identity changes to registered consumers (issue #8; contract: docs/sync-push.md).

A push is a feed page (apps.oidc.feedpage) signed with the issuer's key and POSTed to the consumer's declared URL. The consumer replies with
its own cursor, and the next push starts exactly there. That one rule gives the delivery guarantees without any queue of messages:

  * in order, one in flight per consumer: nothing newer is sent until the last reply is in;
  * at least once: a page the consumer did not take is simply built again from the cursor it reported (a rebuilt page is never staler);
  * gaps are visible: every page names the position it follows (`after`), so a consumer that missed one sees `after` ahead of its cursor;
  * no change is lost while a consumer is down: its cursor does not move, so everything since is pushed when it returns.

The state is one row per subscription (PushEndpoint). The worker (`manage.py push_changes`) wakes on Postgres NOTIFY, which the feed
trigger issues at COMMIT, and on a timer. It needs the signing key and the database, nothing else: no queue, no Redis."""
import json
import logging
import urllib.error
import urllib.request
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from jwcrypto import jwt
from oauth2_provider.settings import oauth2_settings
from oauth2_provider.utils import jwk_from_pem

from . import feedpage, services
from .models import PushEndpoint

log = logging.getLogger(__name__)
JWT_TYPE = "agora-push+jwt"  # the JWS `typ`: a push can never be mistaken for an ID token, nor the reverse
CONTENT_TYPE = "application/jwt"
MAX_REPLY_BYTES = 4096


class DeliveryError(Exception):
    """The consumer could not be reached or did not answer HTTP (connection, TLS, timeout, malformed response)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirect is not followed: the consumer's URL is exactly what the owner declared
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def post(url: str, body: str, timeout: float) -> tuple[int, object]:
    """The one network call. Returns (HTTP status, decoded JSON reply or None). TLS is verified (the default context)."""
    request = urllib.request.Request(
        url, data=body.encode(), method="POST",
        headers={"Content-Type": CONTENT_TYPE, "Accept": "application/json", "User-Agent": "agora-push/1"},
    )
    try:
        with _opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(MAX_REPLY_BYTES)
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read(MAX_REPLY_BYTES)
        exc.close()
    except (urllib.error.URLError, OSError, ValueError) as exc:  # includes timeouts, TLS failures, http.client errors (OSError subclasses)
        raise DeliveryError(f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}"[:200]) from exc
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def sign(sub: PushEndpoint, page: dict, now) -> str:
    """The signed body: a compact JWS (RS256, the issuer's current key, the `kid` the JWKS publishes). `aud` is the sync client's id."""
    key = jwk_from_pem(oauth2_settings.OIDC_RSA_PRIVATE_KEY)
    claims = {
        "iss": settings.AGORA_ISSUER, "aud": sub.profile.application.client_id, "iat": int(now.timestamp()),
        "exp": int(now.timestamp()) + settings.PUSH_JWT_SECONDS, "jti": str(uuid.uuid4()),
        "heartbeat_seconds": settings.PUSH_HEARTBEAT_SECONDS, "page": page,
    }
    token = jwt.JWT(header={"alg": "RS256", "kid": key.thumbprint(), "typ": JWT_TYPE}, claims=claims)
    token.make_signed_token(key)
    return token.serialize()


def is_due(sub: PushEndpoint, head: int, now) -> bool:
    """Send when the consumer's cursor is not at the head (changes pending, or it is ahead of a restored Agora and must be told), or when
    nothing has been confirmed for a heartbeat interval. Never before `next_attempt_at` (the pacing floor and the failure backoff)."""
    if not sub.enabled or sub.next_attempt_at > now:
        return False
    if sub.acked_seq is None or sub.acked_seq != head:
        return True
    return sub.last_success_at is None or now - sub.last_success_at >= timedelta(seconds=settings.PUSH_HEARTBEAT_SECONDS)


def next_due_at(sub: PushEndpoint, head: int):
    """When the worker should look at this subscription next (used to size its sleep)."""
    if sub.acked_seq is not None and sub.acked_seq == head and sub.last_success_at is not None:
        return max(sub.next_attempt_at, sub.last_success_at + timedelta(seconds=settings.PUSH_HEARTBEAT_SECONDS))
    return sub.next_attempt_at


def _backoff(failures: int) -> timedelta:
    return timedelta(seconds=min(2 ** (failures - 1), settings.PUSH_BACKOFF_MAX_SECONDS))


def deliver(sub: PushEndpoint, now=None) -> dict:
    """One delivery attempt for a locked subscription row. Returns a small report (used by the worker's log and by tests)."""
    now = now or timezone.now()
    profile = sub.profile
    head = services.feed_head()
    after = sub.acked_seq if sub.acked_seq is not None else head
    page = feedpage.build_page(profile, after, settings.PUSH_PAGE_LIMIT, with_hashes="sync:credentials" in profile.scopes.split())
    sub.last_attempt_at = now
    report = {"client": profile.application.client_id, "after": after, "next_cursor": page["next_cursor"], "head": head, "ok": False, "error": ""}
    try:
        status, reply = post(sub.url, sign(sub, page, now), settings.PUSH_TIMEOUT_SECONDS)
        cursor = reply.get("cursor") if isinstance(reply, dict) else None
        if status != 200:
            raise DeliveryError(f"HTTP {status}")
        if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0:
            raise DeliveryError("reply is not {\"cursor\": <integer>}")
    except DeliveryError as exc:
        sub.failures += 1
        sub.last_error = str(exc)[:300]
    else:
        sub.acked_seq = cursor  # the consumer's own word on where it is; the next push starts here
        if page["next_cursor"] <= cursor <= services.feed_head():
            sub.failures, sub.last_error, sub.last_success_at = 0, "", now
            report["ok"] = True
        else:  # the consumer did not take the page (a gap, a reset, or it is ahead of Agora's head): it will be told again from where it is
            sub.failures += 1
            sub.last_error = f"consumer reports cursor {cursor} after a push of ({after}, {page['next_cursor']}] at head {head}"[:300]
        report["cursor"] = cursor
    report["error"] = sub.last_error if not report["ok"] else ""
    sub.next_attempt_at = now + (_backoff(sub.failures) if sub.failures else timedelta(seconds=settings.PUSH_MIN_INTERVAL_SECONDS))
    sub.save(update_fields=["acked_seq", "last_attempt_at", "last_success_at", "failures", "last_error", "next_attempt_at"])
    return report


def deliver_due(now=None) -> list[dict]:
    """One pass: every subscription that is due gets one delivery. Rows are locked with SKIP LOCKED for the attempt, so a second worker (a
    deploy overlap) never sends the same stream twice."""
    now = now or timezone.now()
    reports = []
    head = services.feed_head()
    for pk in PushEndpoint.objects.filter(enabled=True).order_by("id").values_list("pk", flat=True):
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            sub = PushEndpoint.objects.select_for_update(skip_locked=True).select_related("profile__application").filter(pk=pk).first()
            if sub is None or not is_due(sub, head, now):
                continue
            reports.append(deliver(sub, now))
    return reports


def next_wake(now=None):
    """Seconds until the earliest subscription could be due again (None if there are none)."""
    now = now or timezone.now()
    head = services.feed_head()
    times = [next_due_at(s, head) for s in PushEndpoint.objects.filter(enabled=True)]
    return max(0.0, (min(times) - now).total_seconds()) if times else None


def status() -> list[dict]:
    """What an operator needs to see: per subscription, where the consumer is against the head and when it last answered."""
    head = services.feed_head()
    rows = []
    for s in PushEndpoint.objects.select_related("profile__application").order_by("profile__application__client_id"):
        rows.append({
            "client_id": s.profile.application.client_id, "audience": s.profile.audience, "url": s.url, "enabled": s.enabled,
            "acked_seq": s.acked_seq, "head": head, "behind": None if s.acked_seq is None else head - s.acked_seq,
            "failures": s.failures, "last_success_at": s.last_success_at, "last_attempt_at": s.last_attempt_at, "last_error": s.last_error,
        })
    return rows
