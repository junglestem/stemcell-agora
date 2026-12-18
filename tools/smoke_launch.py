"""Launch smoke test for a running Agora deployment (issue #7): drives the real HTTP surface and verifies the result in the database.

    python tools/smoke_launch.py --base-url https://agora.<client>.jstem.io          # from the deployment's shell (needs its DATABASE_URL and settings)
    python tools/smoke_launch.py --base-url http://127.0.0.1:18080 --host agora.smoke.jstem.io --forwarded-https   # a local stand-in for the host's proxy

What it exercises, in the order of the issue #7 checklist: the anonymous surface (login page, suite registry, OIDC discovery and JWKS,
the unadvertised break-glass path), local sign-in, break-glass sign-in and its single-use rotation (only with --breakglass), the org tree,
a per-module grant and its downward-only reach, plain and production-site locations, deactivation (record stays, authentication stops), and
the append-only audit entries.

It signs in as the tenant owner (the top in-app authority: there is no platform administrator) and works inside that owner's tenant.

THIS WRITES DATA: in the owner's tenant it creates two throwaway sites and two throwaway users (`...@smoke.example`), it provisions one
throwaway second tenant ("Smoke Other <stamp>", to prove the tenant boundary; there is no in-app way to retire a tenant, so retire it from
the shell), and (with --breakglass) it uses up the break-glass account so it must be rotated afterwards. Run it on a deployment that is
being launched, never on one that holds client data. Nothing is deleted.

Secrets come from the environment only, never arguments: SMOKE_OWNER_EMAIL and SMOKE_OWNER_PASSWORD (the first tenant owner, from
`manage.py bootstrap_tenant`), and BREAKGLASS_PASSWORD (the vaulted break-glass password, with --breakglass). The new test users'
passwords are generated here and set through the real invite link, read from the outbox queue so no mail server is needed.
"""
import argparse
from http.cookiejar import DefaultCookiePolicy
from http.cookies import SimpleCookie
import os
import re
import secrets
import sys
import time
from datetime import datetime, timezone

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, evidence: str = "") -> bool:
    RESULTS.append((name, bool(ok), evidence))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({evidence})" if evidence else ""), flush=True)
    return bool(ok)


class Client:
    """A browser stand-in: its own cookie store (so Secure cookies work against a plain-http local run), CSRF, and optional Host /
    forwarded-scheme overrides for a local run behind no proxy."""

    def __init__(self, base: str, host: str = "", https: bool = False):
        self.base, self.session = base.rstrip("/"), requests.Session()
        self.session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))  # the jar stores nothing; cookies live in self.cookies
        self.cookies: dict[str, str] = {}
        self.cookie_flags: dict[str, dict] = {}
        self.headers = {}
        origin = base.rstrip("/")
        if host:
            self.headers["Host"] = host
            origin = f"{'https' if https else 'http'}://{host}"
        if https:
            self.headers["X-Forwarded-Proto"] = "https"
        self.origin = origin

    def request(self, method: str, path: str, data: dict | None = None, **kw):
        headers = dict(self.headers)
        if method == "POST":
            if "csrftoken" not in self.cookies:  # first state-changing call: any page sets the cookie
                self.request("GET", "/login/")
            data = {**(data or {}), "csrfmiddlewaretoken": self.cookies["csrftoken"]}
            headers.update({"Origin": self.origin, "Referer": self.origin + path})
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        response = self.session.request(method, self.base + path, data=data, headers=headers, allow_redirects=False, timeout=30, **kw)
        for raw in response.raw.headers.getlist("Set-Cookie"):
            jar = SimpleCookie(raw)
            for name, morsel in jar.items():
                if morsel.value == "" or morsel["max-age"] == "0":
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.value
                self.cookie_flags[name] = {"secure": bool(morsel["secure"]), "httponly": bool(morsel["httponly"]), "samesite": morsel["samesite"]}
        return response

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, data=None, **kw):
        return self.request("POST", path, data, **kw)

    def login(self, email: str, password: str) -> bool:
        r = self.post("/login/", {"email": email, "password": password, "next": "/"})
        return r.status_code == 302 and "sessionid" in self.cookies


def invite_link(email: str) -> str:
    """The set-password link from the newest queued invite for `email` (read from the outbox queue, so no mail server is needed)."""
    from apps.outbox.models import OutboxMessage

    msg = OutboxMessage.objects.filter(to_email=email, kind="invite").order_by("-id").first()
    m = re.search(r"https?://\S+/password/set/\S+", msg.body) if msg else None
    return m.group(0) if m else ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--host", default="", help="send this Host header (a local run behind no proxy)")
    ap.add_argument("--forwarded-https", action="store_true", help="send X-Forwarded-Proto: https, as the host's proxy does")
    ap.add_argument("--breakglass", action="store_true", help="also use the break-glass account (single use: rotate it afterwards)")
    args = ap.parse_args()

    from apps.access import services as access
    from apps.access.models import AuditEntry
    from apps.accounts import services as accounts
    from apps.breakglass.models import BreakGlassAccount, BreakGlassEvent
    from apps.locations.models import Location
    from apps.tenancy import services as tenancy

    stamp = datetime.now(timezone.utc).strftime("%y%m%d%H%M%S")
    admin_email, admin_pw = os.environ.get("SMOKE_OWNER_EMAIL", ""), os.environ.get("SMOKE_OWNER_PASSWORD", "")
    if not (admin_email and admin_pw):
        print("Set SMOKE_OWNER_EMAIL and SMOKE_OWNER_PASSWORD (the first tenant owner).", file=sys.stderr)
        return 2
    anon = Client(args.base_url, args.host, args.forwarded_https)
    issuer = settings.AGORA_ISSUER
    print(f"issuer={issuer} base={args.base_url} db={connection.settings_dict['NAME']}")

    # --- 1. the anonymous surface -------------------------------------------------------------------------------------------
    r = anon.get("/healthz")
    check("healthz: anonymous 200 JSON", r.status_code == 200 and r.json().get("status") == "ok", f"{r.status_code} {r.text.strip()}")
    r = anon.get("/login/")
    check("login page serves", r.status_code == 200 and "Sign in" in r.text, f"{r.status_code} text/html, {len(r.text)} bytes")
    login_html = r.text
    css = re.search(r'href="(/static/[^"]+\.css)"', login_html)
    if css:
        rc = anon.get(css.group(1))
        check("static assets served by the app (whitenoise)", rc.status_code == 200, f"{css.group(1)} -> {rc.status_code}")
    r = anon.get("/.well-known/stemcell-suite.json")
    reg = r.json() if r.status_code == 200 else {}
    check("suite registry /.well-known/stemcell-suite.json", r.status_code == 200 and r.headers["Content-Type"].startswith("application/json") and reg.get("schema") == 1 and bool(reg.get("apps")), f"{r.status_code} {r.text.strip()}")
    r = anon.get("/.well-known/openid-configuration")
    disc = r.json() if r.status_code == 200 else {}
    check("OIDC discovery: issuer is the deployment FQDN", disc.get("issuer") == issuer, f"{r.status_code} issuer={disc.get('issuer')}")
    check("OIDC discovery: every endpoint under the issuer", bool(disc) and all(str(disc[k]).startswith(issuer) for k in ("authorization_endpoint", "token_endpoint", "jwks_uri")), f"jwks_uri={disc.get('jwks_uri')}")
    r = anon.get("/.well-known/jwks.json")
    keys = r.json().get("keys", []) if r.status_code == 200 else []
    check("JWKS served with an RS256 signing key and no private material", bool(keys) and all(k.get("alg") == "RS256" and "d" not in k and "p" not in k for k in keys), f"{r.status_code} kids={[k.get('kid') for k in keys]}")
    bg_path = "/" + settings.BREAKGLASS_LOGIN_PATH.strip("/") + "/"
    r = anon.get(bg_path + "login/")
    check("break-glass path exists", r.status_code == 200, f"{bg_path}login/ -> {r.status_code}")
    check("break-glass path unadvertised (not on login page, not in robots)", settings.BREAKGLASS_LOGIN_PATH not in login_html and anon.get("/robots.txt").status_code == 404, "login page has no link; /robots.txt 404")
    r = anon.get("/")
    check("anonymous '/' redirects to sign-in; no suite icon bar for anonymous", r.status_code == 302 and "/login/" in r.headers["Location"] and 'class="app-bar"' not in login_html, f"{r.status_code} -> {r.headers.get('Location')}")

    # --- 2. local login -----------------------------------------------------------------------------------------------------
    bad = Client(args.base_url, args.host, args.forwarded_https)
    check("local sign-in: wrong password refused", not bad.login(admin_email, "definitely-not-the-password"), "no session cookie issued")
    admin = Client(args.base_url, args.host, args.forwarded_https)
    ok = admin.login(admin_email, admin_pw)
    landing = admin.get("/")
    check("local sign-in: the tenant owner signs in and the console is at the root (no tenant path prefix)", ok and landing.status_code == 200 and "/t/" not in landing.text, f"login 302 + / {landing.status_code}")
    check("local sign-in: there is no platform console (the console is tenant scope only)", admin.get("/platform/").status_code == 404, "GET /platform/ 404")
    flags = admin.cookie_flags.get("sessionid", {})
    check("session cookie is HttpOnly + SameSite=Lax" + (" + Secure" if args.forwarded_https or args.base_url.startswith("https") else ""), bool(flags) and flags["httponly"] and flags["samesite"].lower() == "lax" and (flags["secure"] or not (args.forwarded_https or args.base_url.startswith("https"))), str(flags))

    # --- 3. break-glass -----------------------------------------------------------------------------------------------------
    if args.breakglass:
        bg_pw = os.environ.get("BREAKGLASS_PASSWORD", "")
        bg = Client(args.base_url, args.host, args.forwarded_https)
        last_event = BreakGlassEvent.objects.order_by("-id").values_list("id", flat=True).first() or 0
        r = bg.post(bg_path + "login/", {"username": "breakglass", "password": "wrong-" + secrets.token_hex(8)})
        check("break-glass: wrong password refused with the generic message", r.status_code == 200 and "not accepted" in r.text, f"{r.status_code}")
        acct = BreakGlassAccount.objects.get()
        r = bg.post(bg_path + "login/", {"username": acct.username, "password": bg_pw})
        home = bg.get(bg_path)
        check("break-glass: correct vaulted password signs in; triage page shows", r.status_code == 302 and home.status_code == 200 and "riage" in home.text, f"login {r.status_code}, home {home.status_code}")
        kinds = list(BreakGlassEvent.objects.filter(id__gt=last_event).order_by("id").values_list("kind", flat=True))
        check("break-glass: every outcome recorded append-only (failure, success)", "login.failure" in kinds and "login.success" in kinds, f"new events: {kinds}")
        acct.refresh_from_db()
        check("break-glass: account now rotation_required (single use)", acct.rotation_required)
        bg2 = Client(args.base_url, args.host, args.forwarded_https)
        r = bg2.post(bg_path + "login/", {"username": acct.username, "password": bg_pw})
        refused_kinds = list(BreakGlassEvent.objects.order_by("-id").values_list("kind", flat=True)[:3])
        check("break-glass: even the correct password is refused until rotated (and logged)", r.status_code == 200 and bg2.get(bg_path).status_code == 302 and "login.refused_rotation_pending" in refused_kinds, f"{r.status_code}; recent events {refused_kinds}")
        bg.post(bg_path + "logout/")

    # --- 4. org tree, locations, grants -------------------------------------------------------------------------------------
    m1_email, m2_email = (f"{n}-{stamp}@smoke.example" for n in ("member-corp", "member-site"))
    tenant = tenancy.deployment_tenant()
    if tenant is None or landing.status_code != 200:
        print("The owner did not reach the tenant console at '/'; cannot continue.", file=sys.stderr)
        return 1
    other_slug = f"smoke-other-{stamp}"
    other, _other_owner = access.provision_tenant(f"Smoke Other {stamp}", other_slug, f"other-{stamp}@smoke.example", "Other Owner", secrets.token_urlsafe(24))
    corp = tenancy.root_of(tenant)
    site_facts = {"address_line1": "1 Main St", "city": "Springfield", "region": "IL", "postal_code": "62701", "country": "US", "timezone": "UTC"}
    r1 = admin.post(f"/sites-and-companies/sites/create/", {"company": str(corp.pk), "kind": "production_site", "name": f"Plant A {stamp}", **site_facts})
    r2 = admin.post(f"/sites-and-companies/sites/create/", {"company": str(corp.pk), "kind": "facility", "name": f"Warehouse B {stamp}", **site_facts})
    kids = [n for n in tenancy.nodes_of(tenant) if n.parent_id == corp.pk and stamp in n.name]
    check("org tree: the owner adds two child (site) nodes under the corporate node", r1.status_code == 302 and r2.status_code == 302 and len(kids) == 2 and all(k.tenant_id == tenant.pk for k in kids), f"corporate={corp.name!r} new children={sorted(k.name for k in kids)}")
    plant = Location.objects.get(tenant=tenant, name=f"Plant A {stamp}")

    # invites -> real set-password links -> the invited users sign in
    for email, nm in ((m1_email, "Member Corp"), (m2_email, "Member Site")):
        r = admin.post(f"/users-and-access/invite/", {"name": nm, "email": email})
        check(f"invite {nm} queues an invite email (outbox)", r.status_code in (200, 302) and bool(invite_link(email)), f"{r.status_code}")
    passwords = {}
    for email in (m1_email, m2_email):
        link = invite_link(email)
        path = re.sub(r"^https?://[^/]+", "", link)
        pw = secrets.token_urlsafe(18)
        c = Client(args.base_url, args.host, args.forwarded_https)
        c.get(path)
        r = c.post(path, {"password": pw, "confirm": pw})
        passwords[email] = pw
        check(f"invite link sets a password ({email.split('-')[1]})", r.status_code == 200 and "assword" in r.text, f"{r.status_code}")
    m1, m2 = accounts.get_by_email(m1_email), accounts.get_by_email(m2_email)

    def grant(user, node, role):
        return admin.post(f"/users-and-access/{user.pk}/grants/add/", {"node": str(node.pk), "role": role})

    g1 = grant(m1, corp, "agora.right_update")  # the client-app roles (moab.*, canopy.*) are no longer grantable (Option A): their access is the tier and rights claims
    g2 = grant(m2, kids[0], "agora.right_view")
    gl = grant(m1, corp, "agora.right_create")  # a per-user rights override: create (and read) business data at the root
    check("grant: per-module role assigned at the parent node / at one site", g1.status_code in (200, 302) and g2.status_code in (200, 302), f"{g1.status_code}/{g2.status_code}")
    eff1, eff2 = access.effective_grants(m1, "agora"), access.effective_grants(m2, "agora")
    nodes1 = {str(n) for n in eff1.get("agora.right_update", [])}
    check("grant at parent implies access downward to every child node", {str(corp.pk), *(str(k.pk) for k in kids)} <= nodes1, f"agora.right_update reaches {len(nodes1)} nodes: corporate + {len(nodes1) - 1} sites")
    other_nodes = {str(n.pk) for n in tenancy.nodes_of(other)}
    check("no access outside the granted subtree: the other tenant", not (nodes1 & other_nodes), "other tenant's nodes absent from the grant")
    nodes2 = {str(n) for n in eff2.get("agora.right_view", [])}
    sibling = kids[1]
    check("grant at a child does not reach its parent or sibling", nodes2 == {str(kids[0].pk)} and str(corp.pk) not in nodes2 and str(sibling.pk) not in nodes2, f"viewer nodes={len(nodes2)} (just {kids[0].name!r})")
    check("no access for roles not held (other module / other role)", not access.effective_grants(m1, "canopy") and "agora.right_delete" not in eff1, "canopy: none; agora.right_delete: none")

    # a person holding the create right keeps the customer locations
    manager = Client(args.base_url, args.host, args.forwarded_https)
    check("locations: the manager signs in", manager.login(m1_email, passwords[m1_email]) and gl.status_code in (200, 302), f"grant {gl.status_code}")
    r = manager.post("/sites-and-companies/sites/customer/create/", {"name": f"Acme Receiving Dock {stamp}", **site_facts})
    cust = Location.objects.filter(tenant=tenant, name=f"Acme Receiving Dock {stamp}").first()
    check("locations: plain location (customer site, no org node) created", r.status_code == 302 and cust is not None and cust.node_id is None, f"kind={getattr(cust, 'kind', None)}")
    check("locations: production-site location is a location type and nothing more (own org node, same model)", plant.kind == "production_site" and plant.node_id is not None and type(plant) is type(cust), f"kind={plant.kind} node={plant.node.name!r}")
    page = manager.get("/sites-and-companies/sites/")
    check("locations: customer site listed on the Sites page", f"Acme Receiving Dock {stamp}" in page.text, f"{page.status_code}")
    check("the tenant owner has global full CRUD: reads locations too", admin.get("/sites-and-companies/sites/").status_code == 200, "GET sites 200 for the owner")

    # --- 5. deactivation ----------------------------------------------------------------------------------------------------
    victim = Client(args.base_url, args.host, args.forwarded_https)
    check("member can authenticate before deactivation", victim.login(m1_email, passwords[m1_email]) and victim.get("/").status_code in (200, 302), "login + / 200 or 302 (to their tenant console)")
    uid_before = m1.pk
    r = admin.post(f"/users-and-access/{m1.pk}/account/", {"action": "deactivate"})
    check("deactivate: the tenant owner deactivates the user", r.status_code == 302, f"{r.status_code}")
    m1.refresh_from_db()
    check("deactivate: the user record remains (inactive), same id", m1.pk == uid_before and m1.is_active is False, f"id={str(m1.pk)[:8]}… is_active={m1.is_active}")
    again = Client(args.base_url, args.host, args.forwarded_https)
    check("deactivate: a fresh sign-in is refused", not again.login(m1_email, passwords[m1_email]), "no session issued")
    r = victim.get("/")
    check("deactivate: the existing session ends on its next request", r.status_code == 302 and "/login/" in r.headers.get("Location", ""), f"{r.status_code} -> {r.headers.get('Location')}")
    check("deactivate: effective grants are empty", access.effective_grants(m1, "agora") == {}, "")
    from django.db import DatabaseError, transaction

    try:  # raw SQL, so the ORM's PROTECT never gets a say: this is the database's own refusal
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(f"DELETE FROM {m1._meta.db_table} WHERE id = %s", [m1.pk])
        deleted_refused, why = False, "delete succeeded"
    except DatabaseError as exc:
        deleted_refused, why = True, str(exc).strip().splitlines()[0][:100]
    check("users are never deleted: DELETE refused by the database", deleted_refused and m1.__class__.objects.filter(pk=m1.pk).exists(), why)

    # --- 6. audit -----------------------------------------------------------------------------------------------------------
    grant_rows = list(AuditEntry.objects.filter(action="grant.add", tenant=tenant, role__in=["agora.right_update", "agora.right_view"]).order_by("id"))
    actions = sorted(set(AuditEntry.objects.filter(tenant=tenant).values_list("action", flat=True)))
    deact = AuditEntry.objects.filter(action="user.deactivate", target_user=m1).first()
    check("audit: grant assignments recorded (actor, target, role, node)", len(grant_rows) >= 2 and all(g.actor_email == admin_email and g.node_id for g in grant_rows), f"{len(grant_rows)} entries; actions in tenant: {actions}")
    check("audit: deactivation recorded (before/after state)", deact is not None and deact.before == {"is_active": True} and deact.after == {"is_active": False}, f"before={getattr(deact, 'before', None)} after={getattr(deact, 'after', None)}")
    victim_row = grant_rows[0] if grant_rows else None
    refused = {}
    for verb, sql in (("UPDATE", "UPDATE access_auditentry SET role = role WHERE id = %s"), ("DELETE", "DELETE FROM access_auditentry WHERE id = %s")):
        try:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql, [victim_row.pk])
            refused[verb] = "allowed"
        except DatabaseError as exc:
            refused[verb] = str(exc).strip().splitlines()[0][:80]
    check("audit: append-only (UPDATE and DELETE refused by the database)", bool(victim_row) and all(v != "allowed" for v in refused.values()), str(refused))

    print()
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed" + (f"; FAILED: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
