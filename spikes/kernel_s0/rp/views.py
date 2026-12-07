import os

from django.conf import settings
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import identity, oidc
from .models import CachedUser, SyncState


def login(request):
    """Issuer up -> normal OIDC. Issuer down -> cached login form, from the local cache (ruling 5a)."""
    if oidc.issuer_reachable():
        return HttpResponseRedirect(oidc.begin_login(request))
    return HttpResponse(
        "<!doctype html><title>Sign in (Agora unavailable: local cache)</title>"
        '<form method="post" action="/login/cache">'
        '<input name="email"><input name="password" type="password"><button>Sign in</button></form>',
        headers={"X-Login-Mode": "cache"},
    )


def callback(request):
    try:
        oidc.finish_login(request)
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)
    return HttpResponseRedirect("/whoami")


@csrf_exempt  # spike: the cached-login form is a bare POST (K1: CSRF like any login form)
@require_POST
def login_cache(request):
    if oidc.issuer_reachable():
        return JsonResponse({"error": "issuer is up: use the normal login"}, status=409)
    u, reason = identity.cache_login(request.POST.get("email", ""), request.POST.get("password", ""))
    if not u:
        return JsonResponse({"error": reason}, status=503 if reason.startswith("cache-too") else 401)
    identity.start_cache_session(request, u)
    return HttpResponseRedirect("/whoami")


def whoami(request):
    w = identity.resolve(request)
    if not w:
        return JsonResponse({"error": "not signed in"}, status=401)
    return JsonResponse(
        {
            "sub": w.sub, "email": w.email, "name": w.name, "grants": w.grants, "source": w.source,
            "mode": request.session.get("mode"), "auth_time": request.session.get("auth_time"),
        }
    )


def check(request, role, node):
    """Authorization is a string match against the grants the issuer already expanded."""
    w = identity.resolve(request)
    if not w:
        return JsonResponse({"error": "not signed in"}, status=401)
    return JsonResponse({"allowed": w.can(role, node)}, status=200 if w.can(role, node) else 403)


@csrf_exempt
@require_POST
def logout(request):
    request.session.flush()
    return JsonResponse({"ok": True})


def sync_status(request):
    st = SyncState.objects.filter(pk=1).first()
    return JsonResponse(
        {"cursor": st.cursor if st else 0, "age_seconds": identity.sync_age(), "last_error": st.last_error if st else "",
         "cached_users": CachedUser.objects.count()}
    )


def write_probe(request):
    """SPIKE ONLY (S0_WRITE_PROBE=1): try every way this process could write identity data. All must fail."""
    out = {}
    attempts = {
        "orm_update": lambda: CachedUser.objects.all().update(is_active=True),
        "orm_create": lambda: CachedUser.objects.create(
            sub="00000000-0000-0000-0000-000000000001", email="evil@x", name="x", is_active=True, claims={}, seq=0
        ),
        "orm_delete": lambda: CachedUser.objects.all().delete(),
        "raw_update_hash": lambda: connection.cursor().execute("UPDATE s0_rp_cacheduser SET password_hash = 'x'"),
        "raw_truncate": lambda: connection.cursor().execute("TRUNCATE s0_rp_cacheduser"),
        "syncstate_update": lambda: SyncState.objects.all().update(cursor=0),
    }
    from django.db import transaction

    for name, fn in attempts.items():
        try:
            with transaction.atomic():
                fn()
            out[name] = "WROTE"
        except Exception as e:  # noqa: BLE001
            out[name] = type(e).__name__ + ": " + str(e).splitlines()[0][:80]
    return JsonResponse(out)
