#!/usr/bin/env python
"""Agora kernel S0 spike harness (throwaway-grade; the findings are the product).

    .venv/bin/python -m pip install ...        # see spikes/kernel_s0/README.md
    .venv/bin/python spikes/kernel_s0/run_spike.py [--json results.json]

Stands up TWO stacks the way ruling 1 describes them (each with its own database), as real OS processes:

  issuer  = Agora: django-oauth-toolkit OIDC issuer, custom user model, org tree, role catalog, identity feed
  client  = a Moab-shaped app: OIDC relying party, NO user table, read-only identity cache, cached login

then drives them like a browser would, kills the issuer, and checks that people can still log in. Every check
prints PASS / FAIL, LIMIT (a documented limitation that reproduced) or INFO (a measurement). Exit 1 on any FAIL.
"""
import argparse
import base64
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import psycopg
import pgserver
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwcrypto import jwk, jwt

ROOT = Path(__file__).resolve().parents[2]
ISSUER_PUBLIC = "https://agora.s0spike.jstem.io"  # ruling 4: the stack's own Agora FQDN under jstem.io (fictional client)
ISSUER_PORT, RP_PORT = 8101, 8102
ISSUER_INTERNAL = f"http://127.0.0.1:{ISSUER_PORT}"
RP_URL = f"http://127.0.0.1:{RP_PORT}"
REDIRECT = f"{RP_URL}/oidc/callback"
CANOPY_CB = "http://127.0.0.1:9/cb"
TOKEN_SECONDS = 3

RESULTS = []


def record(kind, name, detail=""):
    RESULTS.append({"kind": kind, "name": name, "detail": detail})
    print(f"  [{kind:<5}] {name}" + (f"  — {detail}" if detail else ""), flush=True)


def check(name, ok, detail=""):
    record("PASS" if ok else "FAIL", name, detail)
    return ok


def limit(name, reproduced, detail=""):
    record("LIMIT" if reproduced else "FAIL", name, detail if reproduced else f"did not reproduce: {detail}")


def info(name, detail):
    record("INFO", name, detail)


def phase(title):
    print(f"\n== {title}", flush=True)


# ------------------------------------------------------------------ infrastructure


class Stack:
    def __init__(self, workdir):
        self.dir = Path(workdir)
        self.pg = pgserver.get_server(self.dir / "pg", cleanup_mode="stop")
        self.sock = str(self.dir / "pg")
        self.procs = {}
        self.secrets = {k: secrets.token_urlsafe(32) for k in ("client", "sync", "canopy", "django")}

    def sql(self, db, stmt):
        with psycopg.connect(host=self.sock, dbname=db, user="postgres", autocommit=True) as c:
            cur = c.execute(stmt)
            return cur.fetchall() if cur.description else None

    def url(self, db, user="postgres"):
        return f"postgres://{user}@/{db}?host={self.sock}"

    def new_key(self, name):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        path = self.dir / f"{name}.pem"
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
            )
        )
        return str(path)

    def env(self, which, **extra):
        e = {
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "DJANGO_SECRET_KEY": self.secrets["django"],
            "DJANGO_DEBUG": "1",
            "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost",
            "S0_ISSUER": ISSUER_PUBLIC,
            "S0_TOKEN_SECONDS": str(TOKEN_SECONDS),
        }
        if which == "issuer":
            e.update(
                DJANGO_SETTINGS_MODULE="spikes.kernel_s0.issuer.settings",
                DATABASE_URL=self.url("s0_issuer"),
                S0_OIDC_KEY_FILE=self.key_active,
                S0_OIDC_KEY_INACTIVE_FILES=",".join(self.keys_inactive),
            )
        else:
            e.update(
                DJANGO_SETTINGS_MODULE="spikes.kernel_s0.rp.settings",
                DATABASE_URL=self.url("s0_client", "rp_app"),  # the WEB process: SELECT-only on the cache
                S0_ISSUER_INTERNAL=ISSUER_INTERNAL,
                S0_REDIRECT_URI=REDIRECT,
                S0_CLIENT_SECRET=self.secrets["client"],
                S0_SYNC_CLIENT_SECRET=self.secrets["sync"],
                S0_WRITE_PROBE="1",
            )
        e.update(extra)
        return e

    def manage(self, which, *args, **extra):
        return subprocess.run(
            [sys.executable, "manage.py", *args], cwd=ROOT, env=self.env(which, **extra),
            capture_output=True, text=True, timeout=120,
        )

    def start(self, which, port=None, name=None, **extra):
        port = port or (ISSUER_PORT if which == "issuer" else RP_PORT)
        name = name or which
        p = subprocess.Popen(
            [sys.executable, "manage.py", "runserver", "--noreload", f"127.0.0.1:{port}"],
            cwd=ROOT, env=self.env(which, **extra), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        self.procs[name] = p
        probe = (ISSUER_INTERNAL + "/healthz") if which == "issuer" else (f"http://127.0.0.1:{port}/sync/status")
        for _ in range(100):
            try:
                if requests.get(probe, timeout=1).status_code == 200:
                    return p
            except requests.RequestException:
                time.sleep(0.2)
        raise RuntimeError(f"{which} did not start: {p.stderr.read() if p.poll() is not None else 'timeout'}")

    def stop(self, which):
        p = self.procs.pop(which, None)
        if p:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()

    def sync(self):
        """The sync worker: a different process whose DATABASE_URL is the writer role."""
        return self.manage("client", "sync_identity", DATABASE_URL=self.url("s0_client", "rp_sync"))


class Browser:
    """Just enough browser: cookie jar, manual redirects, the issuer's public FQDN mapped to localhost."""

    def __init__(self):
        self.s = requests.Session()

    @staticmethod
    def rewrite(url):
        return ISSUER_INTERNAL + url[len(ISSUER_PUBLIC):] if url.startswith(ISSUER_PUBLIC) else url

    def follow(self, url, creds=None, stop=None, method="GET", data=None, hops=20):
        for _ in range(hops):
            url = self.rewrite(url)
            r = self.s.request(method, url, data=data, allow_redirects=False, timeout=10)
            if r.status_code in (301, 302, 303, 307):
                loc = urljoin(url, r.headers["Location"])
                if stop and loc.startswith(stop):
                    return r, loc
                url, method, data = loc, "GET", None
                continue
            if creds and 'name="username"' in r.text:
                token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.text).group(1)
                nxt = html.unescape(re.search(r'name="next" value="([^"]*)"', r.text).group(1))
                data = {"username": creds[0], "password": creds[1], "csrfmiddlewaretoken": token, "next": nxt}
                method, creds = "POST", None
                continue
            return r, None
        raise RuntimeError("too many redirects")


def pkce():
    v = secrets.token_urlsafe(48)
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def code_flow(stack, b, client, redirect, creds, *, verifier=None, send_challenge=True, method="S256", extra=None):
    """Authorization-code request from the 'browser'. Returns (code|None, params-of-final-redirect)."""
    v, ch = pkce()
    q = {"response_type": "code", "client_id": client, "redirect_uri": redirect, "scope": "openid email profile",
         "state": "st", "nonce": "nn"}
    if send_challenge:
        q.update(code_challenge=ch, code_challenge_method=method)
    q.update(extra or {})
    r, loc = b.follow(f"{ISSUER_INTERNAL}/authorize/?" + "&".join(f"{k}={v_}" for k, v_ in q.items()), creds=creds, stop=redirect)
    params = {k: v_[0] for k, v_ in parse_qs(urlparse(loc).query).items()} if loc else {"_status": r.status_code, "_body": re.sub(r"<[^>]+>", " ", r.text)[:300]}
    return params.get("code"), params, v


def tokens(stack, client, secret, data):
    return requests.post(ISSUER_INTERNAL + "/token/", data=data, auth=(client, secret), timeout=10)


def exchange(stack, client, secret, redirect, code, verifier):
    return tokens(stack, client, secret, {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                          "code_verifier": verifier})


def verify(raw, expect_aud):
    jwks = jwk.JWKSet.from_json(requests.get(ISSUER_INTERNAL + "/.well-known/jwks.json", timeout=5).text)
    t = jwt.JWT(algs=["RS256"], check_claims={"iss": ISSUER_PUBLIC, "aud": expect_aud})
    t.leeway = 30
    t.deserialize(raw, jwks)
    return json.loads(t.claims), json.loads(t.header)


def token_claims(stack, client, secret, redirect, email, pw, b=None):
    """Full code flow -> (claims, header, token response json)."""
    b = b or Browser()
    code, params, v = code_flow(stack, b, client, redirect, (email, pw))
    assert code, params
    body = exchange(stack, client, secret, redirect, code, v).json()
    claims, header = verify(body["id_token"], client)
    return claims, header, body


# ------------------------------------------------------------------ the spike


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    work = tempfile.mkdtemp(prefix="agora-s0-")
    stack = Stack(work)
    stack.key_active, stack.keys_inactive = stack.new_key("key1"), []
    try:
        run(stack)
    finally:
        for w in list(stack.procs):
            stack.stop(w)
        if not args.keep:
            stack.pg.cleanup()
            shutil.rmtree(work, ignore_errors=True)
    fails = [r for r in RESULTS if r["kind"] == "FAIL"]
    print(f"\n{len(RESULTS)} results: " + ", ".join(
        f"{k}={sum(r['kind'] == k for r in RESULTS)}" for k in ("PASS", "FAIL", "LIMIT", "INFO")))
    if args.json:
        Path(args.json).write_text(json.dumps(RESULTS, indent=1))
    sys.exit(1 if fails else 0)


def run(stack):
    # ---- databases: one per stack (ruling 1), and two DB roles in the client stack
    phase("0. Stand up two stacks")
    for db in ("s0_issuer", "s0_client"):
        stack.sql("postgres", f"CREATE DATABASE {db}")
    for role in ("rp_app", "rp_sync"):
        stack.sql("postgres", f"CREATE ROLE {role} LOGIN")

    # in-process Django for the ISSUER settings (the harness plays 'Agora admin' through the services layer)
    os.environ.update({k: v for k, v in stack.env("issuer").items() if k.startswith(("S0_", "DJANGO", "DATABASE"))})
    sys.path.insert(0, str(ROOT))
    import django
    django.setup()
    from django.core.management import call_command
    call_command("migrate", verbosity=0)
    global M, S, C, A
    from spikes.kernel_s0.issuer import claims as C_, models as M_, services as S_
    from oauth2_provider.models import Application, RefreshToken
    M, S, C, A = M_, S_, C_, Application

    m = stack.manage("client", "migrate", DATABASE_URL=stack.url("s0_client"))
    assert m.returncode == 0, m.stderr
    stack.sql("s0_client", "GRANT ALL ON ALL TABLES IN SCHEMA public TO rp_app, rp_sync")
    stack.sql("s0_client", "GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO rp_app, rp_sync")
    # THE read-only guarantee: the web process's role can read the identity cache and never write it.
    stack.sql("s0_client", "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON s0_rp_cacheduser, s0_rp_syncstate FROM rp_app")
    # ... and the sync worker's role can write the cache and nothing else of consequence.
    stack.sql("s0_client", "REVOKE ALL ON django_session FROM rp_sync")

    # seed (everything through the services layer so the feed sees it)
    acme = S.add_node("ACME", "corporate")
    north, south = S.add_node("North", "site", acme), S.add_node("South", "site", acme)
    PW = {n: f"pw-{n}-{secrets.token_hex(4)}" for n in ("alice", "bob", "carol", "dave", "erin", "frank", "heidi")}
    U = {n: S.create_user(f"{n}@acme.test", PW[n], n.title()) for n in PW}
    for u, node, role in [("alice", acme, "moab.owner"), ("alice", north, "canopy.viewer"), ("bob", north, "moab.operator"),
                          ("carol", acme, "canopy.viewer"), ("dave", acme, "moab.viewer"), ("dave", south, "moab.operator"),
                          ("erin", north, "moab.operator"), ("frank", south, "moab.operator"), ("heidi", north, "moab.viewer")]:
        S.grant(U[u], node, role)
    ids = {"acme": str(acme.pk), "north": str(north.pk), "south": str(south.pk)}

    def app(client_id, secret, grant, redirect="", name=None, skip=True):
        A.objects.create(client_id=client_id, name=name or client_id, client_type="confidential",
                         authorization_grant_type=grant, client_secret=secret, redirect_uris=redirect,
                         algorithm="RS256", skip_authorization=skip)
    app("moab-s0", stack.secrets["client"], "authorization-code", REDIRECT)
    app("moab-s0-sync", stack.secrets["sync"], "client-credentials")
    app("canopy-s0", stack.secrets["canopy"], "authorization-code", CANOPY_CB)

    stack.start("issuer")
    stack.start("client")

    # ---- 1. issuer protocol
    phase("1. django-oauth-toolkit as the OIDC issuer for a client app")
    disc = requests.get(ISSUER_INTERNAL + "/.well-known/openid-configuration", timeout=5).json()
    check("discovery at the spec path; iss is the stack's own FQDN under jstem.io",
          disc["issuer"] == ISSUER_PUBLIC and disc["issuer"].endswith(".jstem.io"), disc["issuer"])
    info("discovery endpoint URLs", f"authorization_endpoint={disc.get('authorization_endpoint')}")
    info("discovery claims_supported", str(disc.get("claims_supported")) + " (custom claims are not advertised)")
    jwks = requests.get(ISSUER_INTERNAL + "/.well-known/jwks.json", timeout=5).json()
    check("JWKS publishes one RS256 key with a kid", len(jwks["keys"]) == 1 and jwks["keys"][0]["alg"] == "RS256")
    kid1 = jwks["keys"][0]["kid"]

    b_alice = Browser()
    r, _ = b_alice.follow(RP_URL + "/login", creds=("alice@acme.test", PW["alice"]))
    me = r.json() if r.status_code == 200 else {}
    check("RP end-to-end: /login -> issuer login -> code+PKCE -> callback -> session", r.status_code == 200 and me.get("email") == "alice@acme.test", str(me)[:100])
    check("  session claims came from the verified ID token", me.get("source") == "token" and me.get("mode") == "oidc")

    c, h, body = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, "alice@acme.test", PW["alice"])
    check("alice's expansion: owner@ACME reaches North and South (inheritance is expanded, never stored)", set(c["grants"].get("moab.owner", [])) == {ids["acme"], ids["north"], ids["south"]})
    check("ID token is RS256, kid matches the published key", h["alg"] == "RS256" and h["kid"] == kid1)
    check("ID token carries iss/aud/sub(uuid)/auth_time/exp/nonce",
          all(k in c for k in ("iss", "aud", "sub", "auth_time", "exp", "nonce")) and c["sub"] == str(U["alice"].pk))
    info("token lifetime (exp-iat)", f"{c['exp'] - c['iat']}s configured={TOKEN_SECONDS}s")
    check("access token is opaque (DOT does not issue JWT access tokens)", body["access_token"].count(".") != 2,
          "claims travel in the ID token / userinfo; resource servers must introspect")
    ui = requests.get(ISSUER_INTERNAL + "/userinfo/", headers={"Authorization": "Bearer " + body["access_token"]}, timeout=5).json()
    check("userinfo returns the same grants as the ID token (one claims function feeds both)", ui.get("grants") == c["grants"])

    # PKCE
    code, p, v = code_flow(stack, Browser(), "canopy-s0", CANOPY_CB, ("alice@acme.test", PW["alice"]), send_challenge=False)
    check("PKCE is required: authorize without a challenge is refused", code is None and "error" in p, str(p))
    code, p, v = code_flow(stack, Browser(), "canopy-s0", CANOPY_CB, ("alice@acme.test", PW["alice"]))
    bad = exchange(stack, "canopy-s0", stack.secrets["canopy"], CANOPY_CB, code, pkce()[0])
    check("PKCE is enforced: wrong verifier -> invalid_grant", bad.status_code == 400 and bad.json().get("error") == "invalid_grant")
    code, p, v = code_flow(stack, Browser(), "canopy-s0", CANOPY_CB, ("alice@acme.test", PW["alice"]), method="plain",
                           extra={"code_challenge": "x" * 50})
    check("PKCE method=plain is refused (needs COMPLIANT_BCP_RFC9700_PKCE_METHOD=True; DOT accepts it by default)", code is None, str(p)[:90])

    # refresh rotation + reuse detection
    rt0 = body["refresh_token"]
    r1 = tokens(stack, "moab-s0", stack.secrets["client"], {"grant_type": "refresh_token", "refresh_token": rt0})
    check("refresh rotates (new refresh token, new ID token)", r1.status_code == 200 and r1.json()["refresh_token"] != rt0 and "id_token" in r1.json())
    reuse = tokens(stack, "moab-s0", stack.secrets["client"], {"grant_type": "refresh_token", "refresh_token": rt0})
    check("reuse of a rotated refresh token is rejected", reuse.status_code == 400, reuse.text[:80])
    again = tokens(stack, "moab-s0", stack.secrets["client"], {"grant_type": "refresh_token", "refresh_token": r1.json()["refresh_token"]})
    info("reuse detection revokes the token family", "yes" if again.status_code == 400 else "NO: the newest token still works")

    # step-up
    b = Browser()
    code, p, v = code_flow(stack, b, "canopy-s0", CANOPY_CB, ("alice@acme.test", PW["alice"]))
    ct1, _ = verify(exchange(stack, "canopy-s0", stack.secrets["canopy"], CANOPY_CB, code, v).json()["id_token"], "canopy-s0")
    time.sleep(1.2)
    code2, p2, v2 = code_flow(stack, b, "canopy-s0", CANOPY_CB, None, extra={"prompt": "none"})
    info("prompt=none with a live SSO session", "returns a code" if code2 else f"no code: {str(p2)[:110]}")
    code3, p3, v3 = code_flow(stack, b, "canopy-s0", CANOPY_CB, ("alice@acme.test", PW["alice"]), extra={"prompt": "login"})
    ct3, _ = verify(exchange(stack, "canopy-s0", stack.secrets["canopy"], CANOPY_CB, code3, v3).json()["id_token"], "canopy-s0")
    check("prompt=login forces re-authentication; auth_time advances (step-up basis)", ct3["auth_time"] > ct1["auth_time"],
          f"{ct1['auth_time']} -> {ct3['auth_time']}")

    # ---- 2. inheritance expanded into claims
    phase("2. Inheritance expanded into token claims at issue time")
    A_, N_, S_id = ids["acme"], ids["north"], ids["south"]
    want = {
        "alice": {"moab.owner": sorted([A_, N_, S_id])},
        "bob": {"moab.operator": [N_]},
        "carol": {},
        "dave": {"moab.operator": [S_id], "moab.viewer": sorted([A_, N_, S_id])},
    }
    for name, exp in want.items():
        c, _, _ = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, f"{name}@acme.test", PW[name])
        check(f"moab token for {name}: effective grants == hand-computed expansion", c["grants"] == exp, json.dumps(c["grants"])[:90])
    ca, _, _ = token_claims(stack, "canopy-s0", stack.secrets["canopy"], CANOPY_CB, "alice@acme.test", PW["alice"])
    cc, _, _ = token_claims(stack, "canopy-s0", stack.secrets["canopy"], CANOPY_CB, "carol@acme.test", PW["carol"])
    check("audience filtering: alice's canopy token carries no moab roles", set(ca["grants"]) == {"canopy.viewer"} and ca["grants"]["canopy.viewer"] == [N_])
    check("audience filtering: carol (canopy-only) gets canopy@ACME expanded, and an empty moab token above", cc["grants"] == {"canopy.viewer": sorted([A_, N_, S_id])})

    east = S.add_node("East", "site", north.parent)  # new site under ACME: nobody is re-granted
    ids["east"] = str(east.pk)
    ca2, _, _ = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, "alice@acme.test", PW["alice"])
    cb2, _, _ = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, "bob@acme.test", PW["bob"])
    check("a new site appears in the corporate owner's NEXT token with no re-grant", ids["east"] in ca2["grants"]["moab.owner"])
    check("...and not in a site-scoped user's token", ids["east"] not in json.dumps(cb2["grants"]))
    S.revoke(U["dave"], south, "moab.operator")
    cd2, _, _ = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, "dave@acme.test", PW["dave"])
    check("revocation shows in the next token", "moab.operator" not in cd2["grants"])
    S.grant(U["dave"], south, "moab.operator")  # restore for later phases

    from spikes.kernel_s0.issuer.claims import expand_grants
    for n_sites in (25, 100, 500):
        kids = {"corp": [f"{secrets.token_hex(16)[:8]}-0000-4000-8000-{i:012d}" for i in range(n_sites)]}
        one = len(json.dumps(expand_grants([("corp", "moab.owner")], kids)))
        three = len(json.dumps(expand_grants([("corp", r) for r in ("moab.owner", "moab.operator", "moab.viewer")], kids)))
        info(f"claim size, corporate grant over {n_sites} sites (uuid node ids)", f"1 role {one:,} B; 3 roles {three:,} B")

    # ---- 3. revocation at the issuer
    phase("3. Deactivated, never deleted")
    erin_tokens = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, "erin@acme.test", PW["erin"])[2]
    heidi_tokens = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, "heidi@acme.test", PW["heidi"])[2]
    M.User.objects.filter(pk=U["erin"].pk).update(is_active=False)  # a write that bypasses the services layer
    raw = tokens(stack, "moab-s0", stack.secrets["client"], {"grant_type": "refresh_token", "refresh_token": erin_tokens["refresh_token"]})
    limit("DOT does not check is_active on refresh: a deactivated user's refresh token still mints tokens",
          raw.status_code == 200, f"status {raw.status_code}")
    S.deactivate_user(U["heidi"])
    via = tokens(stack, "moab-s0", stack.secrets["client"], {"grant_type": "refresh_token", "refresh_token": heidi_tokens["refresh_token"]})
    check("deactivate_user() revokes tokens: refresh is refused", via.status_code == 400)
    code, p, v = code_flow(stack, Browser(), "moab-s0", REDIRECT, ("heidi@acme.test", PW["heidi"]))
    check("a deactivated user cannot sign in at the issuer", code is None)
    check("the user row still exists (never deleted)", M.User.objects.filter(pk=U["heidi"].pk).exists())
    S.rename(U["heidi"], "Former Employee 0007")  # ruling 6 worst case: pseudonymize, keep the link
    check("pseudonymization keeps the sub", str(M.User.objects.get(pk=U["heidi"].pk).pk) == str(U["heidi"].pk))

    # feed ordering under concurrency
    phase("4. Feed ordering")
    import django.db
    results = {}

    def writer(tag, hold):
        with django.db.transaction.atomic():
            S.bump([U[tag].pk])
            results[tag] = M.User.objects.values_list("sync_seq", flat=True).get(pk=U[tag].pk)
            time.sleep(hold)
        results[tag + "_commit"] = time.time()
        django.db.connections.close_all()

    t1 = threading.Thread(target=writer, args=("bob", 1.0))
    t2 = threading.Thread(target=writer, args=("carol", 0.0))
    t1.start(); time.sleep(0.3); t2.start(); t1.join(); t2.join()
    check("feed positions are assigned in commit order (advisory xact lock before nextval)",
          results["bob"] < results["carol"] and results["bob_commit"] <= results["carol_commit"],
          f"bob seq {results['bob']} commits first; carol seq {results['carol']} waited")

    # ---- 5. sync + read-only cache
    phase("5. One-way sync into a read-only cache")
    out = stack.sync()
    check("sync worker pulls the feed", out.returncode == 0, (out.stdout + out.stderr).strip()[:100])
    st = requests.get(RP_URL + "/sync/status", timeout=5).json()
    check("cache holds every user (including the deactivated one)", st["cached_users"] == len(U), str(st))

    def cache_rows():
        return {r[0]: r[1:] for r in stack.sql("s0_client", "SELECT email, claims, password_hash IS NOT NULL, is_active, name FROM s0_rp_cacheduser")}
    rows = cache_rows()
    builder = C.ClaimsBuilder("moab")
    same = all(rows[u.email][0] == {k: v for k, v in builder.build(u).items()} for u in M.User.objects.all())
    check("cached claims == token-path claims for every user (one builder, two paths)", same)
    tok_alice = token_claims(stack, "moab-s0", stack.secrets["client"], REDIRECT, "alice@acme.test", PW["alice"])[0]
    check("alice: cache grants == grants in a freshly issued token", rows["alice@acme.test"][0]["grants"] == tok_alice["grants"])
    check("credential check data only for users with a grant in this audience (carol, heidi: none)",
          rows["alice@acme.test"][1] and not rows["carol@acme.test"][1] and not rows["heidi@acme.test"][1])
    check("deactivated + pseudonymized state propagated", rows["heidi@acme.test"][2] is False and rows["heidi@acme.test"][3] == "Former Employee 0007")
    # a feed consumer without sync:credentials gets no hashes
    t = tokens(stack, "moab-s0-sync", stack.secrets["sync"], {"grant_type": "client_credentials", "scope": "sync:read"}).json()["access_token"]
    feed = requests.get(ISSUER_INTERNAL + "/sync/v1/identity", headers={"Authorization": "Bearer " + t}, timeout=5).json()
    check("scope sync:read alone releases no password hashes", all(u["password_hash"] is None for u in feed["users"]))
    check("feed without a token is refused", requests.get(ISSUER_INTERNAL + "/sync/v1/identity", timeout=5).status_code == 401)
    S.set_password(U["bob"], PW["bob"])
    before = stack.sql("s0_client", "SELECT cursor FROM s0_rp_syncstate")[0][0]
    out = stack.sync()
    after = stack.sql("s0_client", "SELECT cursor FROM s0_rp_syncstate")[0][0]
    check("incremental sync: cursor advances by exactly the one change", out.stdout.strip() == "synced 1 changes" and after > before, out.stdout.strip())

    probe = requests.get(RP_URL + "/_spike/write-probe", timeout=10).json()
    check("no local identity write path: every write attempt from the running web process is denied",
          all("permission denied" in v.lower() or "InsufficientPrivilege" in v for v in probe.values()), json.dumps(probe)[:200])
    cols = [r[0] for r in stack.sql("s0_client", "SELECT table_name FROM information_schema.tables WHERE table_schema='public'")]
    check("the client stack has no user/auth tables at all", not any("auth" in t or "user" in t.replace("cacheduser", "") for t in cols), ",".join(sorted(cols)))
    M.User.objects.filter(pk=U["carol"].pk).update(name="Carol (raw write)")  # bypasses services.py
    out = stack.sync()
    limit("a write that bypasses the services layer is invisible to the feed (cache keeps the old value)",
          out.stdout.strip() == "synced 0 changes", out.stdout.strip() + "; K1 needs a DB trigger so no write path can skip the bump")
    S.resync(M.User.objects.get(pk=U["carol"].pk))
    stack.sync()

    # ---- 6. outage
    phase("6. Agora outage: failover from the cache (rulings 5 and 5a)")
    b_alice2 = Browser()
    r, _ = b_alice2.follow(RP_URL + "/login", creds=("alice@acme.test", PW["alice"]))
    alice_before = r.json()
    check("alice signs in via OIDC while Agora is up", alice_before.get("source") == "token")
    S.deactivate_user(U["frank"])  # a change that has NOT synced when the outage starts
    time.sleep(TOKEN_SECONDS + 1)  # alice's token claims expire during the outage window
    stack.stop("issuer")
    try:
        requests.get(ISSUER_INTERNAL + "/healthz", timeout=1)
        check("issuer is down", False)
    except requests.ConnectionError:
        check("issuer is down (connection refused)", True)

    r = b_alice2.s.get(RP_URL + "/whoami", timeout=10)
    w = r.json()
    check("EXISTING session survives: expired token + unreachable issuer => served from the cache",
          r.status_code == 200 and w["source"] == "cache" and w["grants"] == alice_before["grants"], f"source={w.get('source')}")

    t0 = time.time()
    b = Browser()
    r = b.s.get(RP_URL + "/login", allow_redirects=False, timeout=10)
    fo = time.time() - t0
    check("/login detects the outage and serves the cached-login form (no redirect to a dead issuer)",
          r.status_code == 200 and r.headers.get("X-Login-Mode") == "cache")
    info("failover detection cost on /login (connection refused)", f"{fo * 1000:.0f} ms; the probe timeout is 1.5 s (a blackholed network was not measured)")

    def cache_login(email, pw, br=None):
        br = br or Browser()
        t = time.time()
        r = br.s.post(RP_URL + "/login/cache", data={"email": email, "password": pw}, allow_redirects=True, timeout=15)
        return br, r, time.time() - t

    br, r, _ = cache_login("dave@acme.test", PW["dave"])
    dave = r.json() if r.status_code == 200 else {}
    sess_before = int(stack.sql("s0_client", "SELECT count(*) FROM django_session")[0][0])
    check("FRESH login during the outage (dave: never logged in at this app) works from the cache",
          r.status_code == 200 and dave.get("source") == "cache" and dave.get("mode") == "cache", str(dave)[:120])
    check("cache-login claims == expected expansion", dave.get("grants") == {"moab.operator": [S_id], "moab.viewer": sorted([A_, N_, S_id, ids["east"]])})
    check("authorization during the outage is a string match on cached grants",
          br.s.get(f"{RP_URL}/check/moab.operator/{S_id}").status_code == 200
          and br.s.get(f"{RP_URL}/check/moab.operator/{N_}").status_code == 403)
    _, r_bad, _ = cache_login("dave@acme.test", "wrong")
    check("wrong password refused", r_bad.status_code == 401)
    _, r_h, _ = cache_login("heidi@acme.test", PW["heidi"])
    check("deactivated user (synced before the outage) refused", r_h.status_code == 401, r_h.text)
    _, r_c, _ = cache_login("carol@acme.test", PW["carol"])
    check("user with no grant in this app refused (cache holds no credential data for them)", r_c.status_code == 401, r_c.text)
    times = []
    for _ in range(3):
        times.append(cache_login("nobody@acme.test", "x")[2])
    wrongs = [cache_login("dave@acme.test", "x")[2] for _ in range(3)]
    info("account-existence timing (unknown email vs wrong password)", f"{sum(times)/3*1000:.0f} ms vs {sum(wrongs)/3*1000:.0f} ms")
    _, r_f, _ = cache_login("frank@acme.test", PW["frank"])
    limit("sync-lag window: a deactivation not yet synced when the outage began still lets frank log in from the cache",
          r_f.status_code == 200, "bounded by the sync interval; see report")
    probe = requests.get(RP_URL + "/_spike/write-probe", timeout=10).json()
    check("still no write path during the outage", all("permission denied" in v.lower() for v in probe.values()))
    out = stack.sync()
    st = requests.get(RP_URL + "/sync/status", timeout=5).json()
    check("sync fails cleanly while the issuer is down; the cache keeps serving; the failure is recorded",
          out.returncode == 2 and st["last_error"] and st["cached_users"] == len(U), st["last_error"][:80])

    # a second client instance with a 2 s staleness limit (the main one keeps its warm JWKS cache for phase 7)
    stack.start("client", port=RP_PORT + 1, name="client-stale", S0_SYNC_MAX_STALE_SECONDS="2")
    time.sleep(3)
    r_s = Browser().s.post(f"http://127.0.0.1:{RP_PORT + 1}/login/cache", data={"email": "dave@acme.test", "password": PW["dave"]}, timeout=15)
    check("staleness bound: a cache older than the limit refuses cached logins (fails closed)", r_s.status_code == 503, r_s.text)
    stack.stop("client-stale")

    # ---- 7. recovery
    phase("7. Agora returns (signing key rotated while it was down)")
    key2 = stack.new_key("key2")
    stack.keys_inactive, stack.key_active = [stack.key_active], key2
    stack.start("issuer")
    jwks2 = requests.get(ISSUER_INTERNAL + "/.well-known/jwks.json", timeout=5).json()
    kids = [k["kid"] for k in jwks2["keys"]]
    check("rotation overlap: JWKS publishes the new key and the retired one", len(kids) == 2 and kid1 in kids, f"{len(kids)} keys")
    r = Browser().s.get(RP_URL + "/login", allow_redirects=False, timeout=10)
    check("/login goes back to OIDC once the issuer answers", r.status_code == 302 and r.headers["Location"].startswith(ISSUER_PUBLIC))
    r = b_alice2.s.get(RP_URL + "/whoami", timeout=10)
    w = r.json()
    check("alice's session re-attaches to the issuer: refresh succeeds, ID token verified under the NEW key (JWKS refetch on unknown kid)",
          r.status_code == 200 and w["source"] == "token", f"source={w.get('source')}")
    r = br.s.get(RP_URL + "/whoami", timeout=10)
    check("dave's cache-mode session carries on after recovery", r.status_code == 200 and r.json()["mode"] == "cache")
    S.grant(U["bob"], south, "moab.viewer")
    out = stack.sync()
    rows = cache_rows()
    check("after recovery a new grant reaches the cache on the next pull", "moab.viewer" in rows["bob@acme.test"][0]["grants"], out.stdout.strip())
    rows = cache_rows()
    check("the unsynced deactivation (frank) lands in the cache after recovery", rows["frank@acme.test"][2] is False)


if __name__ == "__main__":
    main()
