"""Who is the caller, and what may they do — from the session plus, when needed, the local cache."""
import time
from dataclasses import dataclass, field

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from . import oidc
from .models import CachedUser, SyncState

# A fixed valid hash so an unknown email costs the same as a wrong password (no account-existence timing oracle).
_DUMMY = make_password("unused")


@dataclass
class Who:
    sub: str
    email: str
    name: str
    grants: dict = field(default_factory=dict)
    source: str = "token"  # token | cache: where THESE claims came from

    def can(self, role, node):
        """Client apps match strings; the issuer already expanded inheritance (report §1)."""
        return node in self.grants.get(role, ())


def sync_age():
    st = SyncState.objects.filter(pk=1).first()
    if not st or not st.last_ok_at:
        return None
    return (timezone.now() - st.last_ok_at).total_seconds()


def cache_fresh_enough():
    age = sync_age()
    return age is not None and age <= settings.S0_SYNC_MAX_STALE_SECONDS


def cache_login(email, password):
    """Credential check against the read-only cache. Returns (CachedUser|None, reason)."""
    if not cache_fresh_enough():
        return None, "cache-too-stale-or-never-synced"
    u = CachedUser.objects.filter(email=email.strip().lower()).first()
    ok = check_password(password, u.password_hash if u and u.password_hash else _DUMMY)
    if not (u and ok):
        return None, "bad-credentials"
    if not u.is_active:
        return None, "deactivated"
    if not u.password_hash:
        return None, "no-access-to-this-app"
    return u, "ok"


def start_cache_session(request, u):
    request.session.cycle_key()
    request.session["mode"] = "cache"
    request.session["sub"] = str(u.sub)
    request.session["auth_time"] = int(time.time())
    request.session["cache_login_at"] = int(time.time())


def _from_cache(sub):
    u = CachedUser.objects.filter(pk=sub).first()
    if not u or not u.is_active or not u.claims["grants"]:
        return None
    return Who(u.claims["sub"], u.claims["email"], u.claims["name"], u.claims["grants"], "cache")


def resolve(request):
    """Current Who or None (= not signed in / revoked).

    * oidc session, token claims still fresh      -> the token's claims (source=token)
    * oidc session, claims expired, issuer up     -> rotate refresh; denied = sign out
    * oidc session, claims expired, issuer DOWN   -> keep the session alive from the cache (existing sessions fail
      over too); deactivation/revocation already synced still takes effect
    * cache session                               -> always the cache: every sync propagates grant changes."""
    s = request.session
    sub = s.get("sub")
    if not sub:
        return None
    mode = s.get("mode")
    if mode == "oidc":
        if s.get("claims_exp", 0) > time.time():
            c = s["claims"]
            return Who(c["sub"], c["email"], c["name"], c["grants"], "token")
        status = oidc.try_refresh(request)
        if status == "ok":
            c = s["claims"]
            return Who(c["sub"], c["email"], c["name"], c["grants"], "token")
        if status == "denied":
            s.flush()
            return None
        return _from_cache(sub)  # down
    if mode == "cache":
        if time.time() - s.get("cache_login_at", 0) > settings.S0_CACHE_SESSION_SECONDS:
            s.flush()
            return None
        return _from_cache(sub)
    return None
