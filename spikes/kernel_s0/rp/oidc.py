"""Minimal OIDC relying party (authorization code + PKCE S256, confidential client) over jwcrypto + requests,
both of which django-oauth-toolkit already depends on: zero new top-level dependencies."""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode

import requests
from django.conf import settings
from jwcrypto import jwk, jwt

TIMEOUT = float(getattr(settings, "S0_HTTP_TIMEOUT", 1.5))
_jwks_cache = {"at": 0.0, "keys": None}


def _fetch(path, **kw):
    return requests.get(settings.S0_ISSUER_INTERNAL + path, timeout=TIMEOUT, **kw)


def issuer_reachable() -> bool:
    """Down = cannot connect / times out / 5xx. A 4xx is the issuer talking, so it is not 'down'."""
    try:
        return _fetch("/.well-known/openid-configuration").status_code < 500
    except requests.RequestException:
        return False


def _jwks(force=False):
    if force or _jwks_cache["keys"] is None or time.time() - _jwks_cache["at"] > 600:
        _jwks_cache["keys"] = jwk.JWKSet.from_json(_fetch("/.well-known/jwks.json").text)
        _jwks_cache["at"] = time.time()
    return _jwks_cache["keys"]


def verify_id_token(raw, nonce=None):
    """Signature (RS256 only, key picked by kid; JWKS refetched once on an unknown kid = rotation), iss, aud, exp."""
    checks = {"iss": settings.S0_ISSUER, "aud": settings.S0_CLIENT_ID}
    for force in (False, True):
        try:
            t = jwt.JWT(algs=["RS256"], check_claims=checks)
            t.leeway = 5  # jwcrypto's default exp/nbf leeway is 60 s: far too loose for minutes-lived tokens
            t.deserialize(raw, _jwks(force))
            break
        except jwt.JWTMissingKey:
            if force:
                raise
    claims = json.loads(t.claims)
    if nonce is not None and claims.get("nonce") != nonce:
        raise ValueError("nonce mismatch")
    return claims


def begin_login(request):
    state, nonce, verifier = (secrets.token_urlsafe(24) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    request.session["oidc"] = {"state": state, "nonce": nonce, "verifier": verifier}
    q = urlencode(
        {
            "response_type": "code",
            "client_id": settings.S0_CLIENT_ID,
            "redirect_uri": settings.S0_REDIRECT_URI,
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{settings.S0_ISSUER}/authorize/?{q}"  # the browser goes to the PUBLIC issuer FQDN


def _token(data):
    return requests.post(
        settings.S0_ISSUER_INTERNAL + "/token/",
        data=data,
        auth=(settings.S0_CLIENT_ID, settings.S0_CLIENT_SECRET),
        timeout=TIMEOUT,
    )


def finish_login(request):
    """Handle /oidc/callback. Returns the claims dict stored in the session; raises ValueError on any failure."""
    saved = request.session.pop("oidc", None)
    if not saved or request.GET.get("state") != saved["state"] or "code" not in request.GET:
        raise ValueError("bad state or no code")
    r = _token(
        {
            "grant_type": "authorization_code",
            "code": request.GET["code"],
            "redirect_uri": settings.S0_REDIRECT_URI,
            "code_verifier": saved["verifier"],
        }
    )
    if r.status_code != 200:
        raise ValueError(f"token endpoint: {r.status_code} {r.text[:120]}")
    body = r.json()
    claims = verify_id_token(body["id_token"], saved["nonce"])
    store_oidc_session(request, claims, body.get("refresh_token"))
    return claims


def store_oidc_session(request, claims, refresh_token):
    request.session["mode"] = "oidc"
    request.session["sub"] = claims["sub"]
    request.session["claims"] = {k: claims[k] for k in ("sub", "email", "name", "grants")}
    request.session["claims_exp"] = claims["exp"]
    request.session["auth_time"] = claims.get("auth_time")
    if refresh_token:
        request.session["refresh"] = refresh_token


def try_refresh(request):
    """'ok' (claims renewed) | 'denied' (issuer says no: revoked/deactivated) | 'down' (issuer unreachable)."""
    rt = request.session.get("refresh")
    if not rt:
        return "denied"
    try:
        r = _token({"grant_type": "refresh_token", "refresh_token": rt})
    except requests.RequestException:
        return "down"
    if r.status_code >= 500:
        return "down"
    if r.status_code != 200:
        return "denied"
    body = r.json()
    store_oidc_session(request, verify_id_token(body["id_token"]), body.get("refresh_token"))
    return "ok"
