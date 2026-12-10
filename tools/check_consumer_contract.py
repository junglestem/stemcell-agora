"""Check a live Agora against the consumer contract (docs/consumer-contract.md) the way a client app uses it. HTTP only: no database
access and no Agora code, so it runs from a client's side too. It writes nothing in Agora (it signs a user in and pulls the feed).

    python tools/check_consumer_contract.py --base-url https://agora.<stack>.jstem.io --audience canopy \
        --redirect-uri https://canopy.<stack>.jstem.io/oidc/callback/
    python tools/check_consumer_contract.py --base-url http://127.0.0.1:18081 --host agora.<stack>.jstem.io --forwarded-https ...   # a local run behind no proxy

Secrets come from the environment only, never arguments:
    CONTRACT_LOGIN_SECRET   the audience's login client secret (`canopy-login` / `moab-login`): the back-channel credential check
    CONTRACT_WEB_SECRET     the audience's web client secret (`canopy` / `moab`; the superseded redirect flow)
    CONTRACT_SYNC_SECRET    its sync client secret (`canopy-sync` / `moab-sync`), declared with sync:credentials
    CONTRACT_USER_EMAIL, CONTRACT_USER_PASSWORD   an ACTIVE user this audience reaches (Option A: the tenant owner, or for Moab any tier with read access)
Exit status 1 when any check fails.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sys
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlparse

import requests
from jwcrypto import jwk, jwt

RESULTS = []


def check(name, ok, evidence=""):
    RESULTS.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({evidence})" if evidence else ""), flush=True)
    return bool(ok)


def pbkdf2_ok(password: str, encoded: str) -> bool:
    """Django's `pbkdf2_sha256$iterations$salt$b64hash`, verified with the standard library (the only algorithm Agora issues)."""
    algo, iterations, salt, digest = encoded.split("$")
    if algo != "pbkdf2_sha256":
        return False
    raw = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations))
    return secrets.compare_digest(base64.b64encode(raw).decode(), digest)


class Agora:
    def __init__(self, base, host, https):
        self.base, self.headers, self.cookies = base.rstrip("/"), {}, {}
        if host:
            self.headers["Host"] = host
        if https:
            self.headers["X-Forwarded-Proto"] = "https"
        self.origin = f"{'https' if https else urlparse(base).scheme}://{host or urlparse(base).netloc}"

    def call(self, method, path, data=None, headers=None, **kw):
        h = {**self.headers, **(headers or {})}
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        r = requests.request(method, self.base + path, data=data, headers=h, allow_redirects=False, timeout=30, **kw)
        for raw in r.raw.headers.getlist("Set-Cookie"):
            for name, morsel in SimpleCookie(raw).items():
                self.cookies[name] = morsel.value
        return r

    def sign_in(self, email, password):
        self.call("GET", "/login/")
        data = {"email": email, "password": password, "csrfmiddlewaretoken": self.cookies.get("csrftoken", "")}
        r = self.call("POST", "/login/", data, headers={"Origin": self.origin, "Referer": self.origin + "/login/"})
        return r.status_code == 302 and "sessionid" in self.cookies


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--host", default="", help="send this Host header (a local run behind no proxy); the issuer is then https://<host>")
    ap.add_argument("--forwarded-https", action="store_true", help="send X-Forwarded-Proto: https, as the host's proxy does")
    ap.add_argument("--audience", required=True, choices=["canopy", "moab"])
    ap.add_argument("--redirect-uri", required=True, help="the redirect URI registered for the web client")
    args = ap.parse_args()
    env = {k: os.environ.get(k, "") for k in ("CONTRACT_LOGIN_SECRET", "CONTRACT_WEB_SECRET", "CONTRACT_SYNC_SECRET", "CONTRACT_USER_EMAIL", "CONTRACT_USER_PASSWORD")}
    missing = [k for k, v in env.items() if not v]
    if missing:
        print("missing environment: " + ", ".join(missing), file=sys.stderr)
        return 2
    aud = args.audience
    issuer = f"https://{args.host}" if args.host else args.base_url.rstrip("/")
    agora = Agora(args.base_url, args.host, args.forwarded_https)
    path = lambda url: url[len(issuer):] if url.startswith(issuer) else None  # noqa: E731  (an endpoint on the public issuer, as a path)

    # 1. discovery and keys
    doc = agora.call("GET", "/.well-known/openid-configuration").json()
    check("discovery: issuer is the configured one", doc.get("issuer") == issuer, doc.get("issuer"))
    check("discovery: endpoints are on the public issuer", all(path(doc.get(k, "")) for k in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "jwks_uri")))
    check("discovery: RS256 only, code only, PKCE S256 only", (doc["id_token_signing_alg_values_supported"], doc["response_types_supported"], doc["code_challenge_methods_supported"]) == (["RS256"], ["code"], ["S256"]))
    raw_keys = agora.call("GET", "/.well-known/jwks.json").content.decode()
    published = json.loads(raw_keys)["keys"]
    check("jwks: at least one RS256 key, each with a kid", bool(published) and all(k.get("kid") and k.get("alg") == "RS256" for k in published), len(published))
    keys = jwk.JWKSet.from_json(raw_keys)

    # 2a. sign-in as the app's own login screen does it: the back-channel credential check (the password grant of the login client)
    tok = path(doc["token_endpoint"])
    login = {"grant_type": "password", "scope": "openid profile email", "client_id": f"{aud}-login", "client_secret": env["CONTRACT_LOGIN_SECRET"]}
    ok = agora.call("POST", tok, {**login, "username": env["CONTRACT_USER_EMAIL"], "password": env["CONTRACT_USER_PASSWORD"]})
    check("back-channel: valid credentials are accepted for the login client", ok.status_code == 200 and "access_token" in ok.json(), ok.status_code)
    if ok.status_code == 200:
        me = agora.call("GET", path(doc["userinfo_endpoint"]), headers={"Authorization": f"Bearer {ok.json()['access_token']}"}).json()
        check("back-channel: /userinfo/ names the identity (sub, email, a tier and view-only rights, legacy grants only for this audience)", bool(me.get("sub")) and me.get("email") == env["CONTRACT_USER_EMAIL"].strip().lower()
              and bool(me.get("tier")) and bool(me.get("rights", {}).get("view")) and set(me["rights"]) == {"view"} and all(role.startswith(aud + ".") for role in me.get("grants", {})), (me.get("tier"), sorted(me.get("rights", {}))))
        revoked = agora.call("POST", "/revoke_token/", {"token": ok.json()["access_token"], "client_id": login["client_id"], "client_secret": login["client_secret"]})
        check("back-channel: the token is revoked once the identity is read", revoked.status_code == 200, revoked.status_code)
    wrong = agora.call("POST", tok, {**login, "username": env["CONTRACT_USER_EMAIL"], "password": "not the password at all"})
    check("back-channel: invalid credentials are refused (invalid_grant)", wrong.status_code == 400 and wrong.json().get("error") == "invalid_grant", wrong.status_code)
    stranger = agora.call("POST", tok, {**login, "client_id": "not-a-registered-client", "username": env["CONTRACT_USER_EMAIL"], "password": env["CONTRACT_USER_PASSWORD"]})
    check("back-channel: an unregistered client is refused (invalid_client)", stranger.status_code == 401 and stranger.json().get("error") == "invalid_client", stranger.status_code)
    wrong_kind = agora.call("POST", tok, {"grant_type": "password", "scope": "openid", "client_id": aud, "client_secret": env["CONTRACT_WEB_SECRET"], "username": env["CONTRACT_USER_EMAIL"], "password": env["CONTRACT_USER_PASSWORD"]})
    check("back-channel: a web client may not use the password grant", wrong_kind.status_code == 400 and "access_token" not in wrong_kind.json(), wrong_kind.status_code)

    # 2. the superseded redirect flow (still registered): code + PKCE, then every ID token check v2 listed
    check("sign-in at the issuer (local form)", agora.sign_in(env["CONTRACT_USER_EMAIL"], env["CONTRACT_USER_PASSWORD"]))
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state, nonce = secrets.token_urlsafe(8), secrets.token_urlsafe(8)
    r = agora.call("GET", path(doc["authorization_endpoint"]), params={
        "response_type": "code", "client_id": aud, "redirect_uri": args.redirect_uri, "scope": "openid profile email", "state": state,
        "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
    query = parse_qs(urlparse(r.headers.get("Location", "")).query)
    check("authorize: redirect to the registered URI with code, state and iss", r.status_code == 302 and r.headers["Location"].startswith(args.redirect_uri)
          and query.get("state") == [state] and query.get("iss") == [issuer] and "code" in query, r.status_code)
    if "code" not in query:
        return 1
    plain = agora.call("GET", path(doc["authorization_endpoint"]), params={"response_type": "code", "client_id": aud, "redirect_uri": args.redirect_uri, "scope": "openid", "state": "s", "code_challenge": challenge, "code_challenge_method": "plain"})
    check("authorize: PKCE `plain` is refused", "code" not in parse_qs(urlparse(plain.headers.get("Location", "")).query))
    basic = base64.b64encode(f"{aud}:{env['CONTRACT_WEB_SECRET']}".encode()).decode()
    t = agora.call("POST", path(doc["token_endpoint"]), {"grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": args.redirect_uri, "code_verifier": verifier}, headers={"Authorization": f"Basic {basic}"})
    if not check("token: code exchange (basic client auth)", t.status_code == 200, t.status_code):
        return 1
    token = t.json()
    claims = json.loads(jwt.JWT(jwt=token["id_token"], key=keys, algs=["RS256"], check_claims={"iss": issuer, "aud": aud}).claims)
    check("id token: RS256 signature, iss, aud verified against the JWKS", True)
    check("id token: nonce matches, exp within five minutes of iat", claims.get("nonce") == nonce and 0 < claims["exp"] - claims["iat"] <= 600, claims["exp"] - claims["iat"])
    check("claims: sub, email, name, tier, rights (view only), and legacy grants only for this audience", {"sub", "email", "name", "grants", "tier", "rights"} <= set(claims) and bool(claims["tier"])
          and set(claims["rights"]) == {"view"} and bool(claims["rights"]["view"]) and all(role.startswith(aud + ".") for role in claims["grants"]), (claims.get("tier"), sorted(claims["rights"])))
    info = agora.call("GET", path(doc["userinfo_endpoint"]), headers={"Authorization": f"Bearer {token['access_token']}"}).json()
    check("userinfo equals the ID token claims", all(info.get(k) == claims[k] for k in ("sub", "email", "name", "grants", "tier", "rights")))
    again = agora.call("POST", path(doc["token_endpoint"]), {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": aud, "client_secret": env["CONTRACT_WEB_SECRET"]})
    check("refresh: rotates the refresh token", again.status_code == 200 and again.json()["refresh_token"] != token["refresh_token"])
    replay = agora.call("POST", path(doc["token_endpoint"]), {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": aud, "client_secret": env["CONTRACT_WEB_SECRET"]})
    check("refresh: replaying the old token is refused (invalid_grant)", replay.status_code == 400 and replay.json().get("error") == "invalid_grant")
    bad = agora.call("POST", path(doc["token_endpoint"]), {"grant_type": "authorization_code", "code": "x", "client_id": aud, "client_secret": "not-the-secret"})
    check("token: a wrong client secret is invalid_client (401)", bad.status_code == 401 and bad.json().get("error") == "invalid_client")

    # 3. the feed: client credentials, a full pull, the same grants as the token, a cached login that needs no Agora
    s = agora.call("POST", path(doc["token_endpoint"]), {"grant_type": "client_credentials", "client_id": f"{aud}-sync", "client_secret": env["CONTRACT_SYNC_SECRET"], "scope": "sync:read sync:credentials"})
    check("feed: client-credentials token for the sync client", s.status_code == 200, s.status_code)
    auth, cursor, pages, users, epoch = {"Authorization": f"Bearer {s.json()['access_token']}"}, 0, 0, {}, None
    while True:
        page = agora.call("GET", "/sync/v1/feed", params={"after": cursor, "limit": 500}, headers=auth).json()
        pages += 1
        if pages == 1:
            check("feed: version 1, issuer and audience echoed", (page["version"], page["issuer"], page["audience"]) == (1, issuer, aud), (page["version"], page["audience"]))
            check("feed: the page names the position it follows (`after`), which the apply rule and the push rely on", page.get("after") == 0, page.get("after"))
            policy = page.get("policy", {})
            check("feed: `policy.cached_login_max_age_seconds` is a positive integer (the provisioned cached-login limit)",
                  isinstance(policy.get("cached_login_max_age_seconds"), int) and policy["cached_login_max_age_seconds"] > 0, policy)
        epoch = page["epoch"]
        users.update({u["sub"]: u for u in page["users"]})
        done = not page["has_more"] or page["next_cursor"] == cursor
        cursor = page["next_cursor"]  # the cursor is where the last page ended, also when it was the last
        if done:
            break
    me = users.get(claims["sub"], {})
    check("feed: the user's grants equal the ID token's (one builder)", me.get("grants") == claims["grants"])
    check("feed: only this audience's roles, never agora.*", all(r.startswith(aud + ".") for u in users.values() for r in u["grants"]))
    check("feed: the user's tier and rights equal the ID token's (one builder)", (me.get("tier"), me.get("rights")) == (claims.get("tier"), claims.get("rights")))
    check("feed: a cached login works from the cache alone (PBKDF2-SHA256)", bool(me.get("password_hash")) and pbkdf2_ok(env["CONTRACT_USER_PASSWORD"], me["password_hash"]))
    check("feed: a wrong password does not", not pbkdf2_ok("not the password", me.get("password_hash", "pbkdf2_sha256$1$x$y")))
    check("feed: only entitled active users carry a hash", all(u["password_hash"] is None for u in users.values() if not (u["is_active"] and u["tier"] is not None)))
    check("feed: stable epoch and head >= cursor", bool(epoch) and page["head"] >= cursor)
    follow = agora.call("GET", "/sync/v1/feed", params={"after": cursor, "limit": 500}, headers=auth).json()
    check("feed: a page after the cursor is empty and follows it (after == next_cursor == the cursor)", (follow["after"], follow["next_cursor"], follow["users"]) == (cursor, cursor, []), (follow["after"], follow["next_cursor"]))
    check("feed: a user's access token is not a feed credential", agora.call("GET", "/sync/v1/feed", headers={"Authorization": f"Bearer {token['access_token']}"}).status_code == 401)
    check("feed: no token is 401", agora.call("GET", "/sync/v1/feed").status_code == 401)

    failed = RESULTS.count(False)
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
