"""Helpers that drive the issuer like a browser and a relying party would: sign in, authorize with PKCE, exchange the code, verify the
ID token's signature against the published JWKS."""
import base64
import hashlib
import json
import secrets
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from django.test import override_settings
from jwcrypto import jwk, jwt

from apps.oidc import clients
from config import testkit

CLIENTS_TOML = """
[[clients]]
id = "moab"
name = "Moab"
kind = "web"
audience = "moab"
redirect_uris = ["https://moab.acme.jstem.io/oidc/callback/"]

[[clients]]
id = "canopy"
name = "Canopy"
kind = "web"
audience = "canopy"
redirect_uris = ["https://canopy.acme.jstem.io/oidc/callback/"]

[[clients]]
id = "moab-sync"
name = "Moab identity cache"
kind = "sync"
audience = "moab"
push_url = "https://moab.acme.jstem.io/sync/push/"

[[clients]]
id = "canopy-sync"
name = "Canopy identity cache"
kind = "sync"
audience = "canopy"
scopes = ["sync:read"]
push_url = "https://canopy.acme.jstem.io/sync/push/"
"""
REDIRECT = {"moab": "https://moab.acme.jstem.io/oidc/callback/", "canopy": "https://canopy.acme.jstem.io/oidc/callback/"}

with_issuer_key = override_settings(
    OAUTH2_PROVIDER=testkit.oauth2_provider_settings(),
    OIDC_RSA_PRIVATE_KEY=testkit.test_key_pem(),
)


def register_clients() -> dict:
    """Declare the four test clients; returns {client_id: plaintext secret}."""
    return {a.client_id: a.secret for a in clients.apply(clients.parse(CLIENTS_TOML))}


def pkce_pair():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def sign_in(client, email, password=testkit.PASSWORD):
    response = client.post("/login/", {"email": email, "password": password})
    assert response.status_code == 302, response.content[:300]


def authorize(client, client_id="moab", *, challenge, method="S256", scope="openid profile email", **extra):
    params = {
        "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT.get(client_id, ""), "scope": scope, "state": "st8",
        "nonce": "n0nce", "code_challenge": challenge, "code_challenge_method": method, **extra,
    }
    return client.get("/authorize/", params)


def code_from(response) -> str:
    assert response.status_code == 302, (response.status_code, response.content[:300])
    query = parse_qs(urlparse(response["Location"]).query)
    assert "code" in query, response["Location"]
    return query["code"][0]


def exchange(client, client_id, secret, code, verifier):
    return client.post("/token/", {
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT[client_id], "code_verifier": verifier,
        "client_id": client_id, "client_secret": secret,
    })


def login_and_tokens(client, email, client_id, secrets_by_client, **authorize_extra):
    """Full code+PKCE round trip for a signed-in or to-be-signed-in user. Returns the token endpoint's JSON."""
    verifier, challenge = pkce_pair()
    response = authorize(client, client_id, challenge=challenge, **authorize_extra)
    token = exchange(client, client_id, secrets_by_client[client_id], code_from(response), verifier)
    assert token.status_code == 200, token.content
    return token.json()


def verified_claims(client, id_token: str) -> dict:
    """Verify the ID token's RS256 signature against the issuer's PUBLISHED key set and return its claims."""
    keys = jwk.JWKSet.from_json(client.get("/.well-known/jwks.json").content.decode())
    token = jwt.JWT(jwt=id_token, key=keys, algs=["RS256"])
    return json.loads(token.claims)


def client_credentials(client, client_id, secret, scope):
    return client.post("/token/", {"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret, "scope": scope})


def bearer(access_token):
    return {"HTTP_AUTHORIZATION": f"Bearer {access_token}"}


class ReferenceCache:
    """The cache side of the contract (docs/sync-feed.md, docs/sync-push.md), in about a hundred lines: one `apply` for pulled and pushed
    pages, a push receiver, the freshness clock of cached login, claims and password checks from what was synced, and no identity write
    anywhere else. The feed and push tests drive it; the Moab and Canopy cutover builds the same behaviour over its own read-only tables."""

    PUSH_TYPE = "agora-push+jwt"

    def __init__(self):
        self.users, self.nodes, self.tenants = {}, {}, {}
        self.cursor, self.epoch = 0, None
        self.reconcile_needed = False  # set when a push showed a gap or this cache was reset: the sync process pulls
        self.heartbeat_seconds = None
        self.max_age = None  # the cached-login limit Agora advertises in every page (`policy`); a deployment may only override it locally
        self.last_synced_at = self.outage_since = None
        self.outage_duration = timedelta()

    # --- the one apply rule: pulled and pushed pages go through here -------------------------------------------------------------
    def apply(self, page: dict, now=None) -> str:
        """Returns what happened to the page: "reset" (Agora's feed history is not the one this cache followed: everything is dropped, the
        next pull starts at 0), "gap" (the page follows a position this cache has not reached: nothing applied, reconcile), "stale" (it
        follows a position this cache already passed: nothing applied, a duplicate or an old page that was overtaken), or "applied".
        The check and the write are one transaction in a real cache (the cursor row is locked), so two pages never interleave."""
        if self.epoch not in (None, page["epoch"]):
            return self._reset()
        if page["after"] > self.cursor:
            self.reconcile_needed = True
            return "gap"
        if page["after"] < self.cursor:
            return "stale"  # decided BEFORE the head check: an old page's head is naturally behind the cursor and must not wipe the cache
        if page["head"] < self.cursor:
            return self._reset()  # follows our cursor exactly, yet Agora's head is behind it: Agora was restored from a backup nobody announced
        self.epoch = page["epoch"]
        self.max_age = page["policy"]["cached_login_max_age_seconds"]
        for row in page["tenants"]:
            self.tenants[row["id"]] = row
        for row in page["nodes"]:
            self.nodes[row["id"]] = row
        for row in page["users"]:
            self.users[row["sub"]] = row
        self.cursor = page["next_cursor"]
        self.reconcile_needed = self.reconcile_needed and page["head"] > self.cursor
        self.contact(now, current=self.cursor == page["head"])
        return "applied"

    def _reset(self):
        self.users, self.nodes, self.tenants, self.cursor, self.epoch = {}, {}, {}, 0, None
        self.reconcile_needed = True
        self.last_synced_at = None
        return "reset"

    def pull(self, client, token, limit=500):
        """Initial sync and reconciliation: pull from the cursor until caught up."""
        while True:
            response = client.get("/sync/v1/feed", {"after": self.cursor, "limit": limit}, **bearer(token))
            assert response.status_code == 200, response.content
            page = response.json()
            before = self.cursor
            result = self.apply(page)
            assert result in ("reset", "applied"), result  # a pull follows our own cursor, so it can be neither a gap nor stale
            if result == "reset":
                continue  # pull again from zero
            if not page["has_more"] or self.cursor == before:
                return page

    # --- the push receiver --------------------------------------------------------------------------------------------------------
    def receive_push(self, body: str, jwks: str, *, issuer: str, client_id: str, now=None) -> tuple[int, dict]:
        """What the consumer's `POST` endpoint does. Returns (HTTP status, JSON reply). The reply is always the cursor AFTER processing: Agora
        sends the next push from it. A push that fails verification is a 400 and changes nothing."""
        token = jwt.JWT(algs=["RS256"], expected_type="JWS", check_claims={"iss": issuer, "aud": client_id, "exp": None})  # `exp` listed: required AND checked
        token.leeway = 5
        try:
            token.deserialize(body, jwk.JWKSet.from_json(jwks))
            header, claims = json.loads(token.header), json.loads(token.claims)
        except (jwt.JWException, ValueError, KeyError) as exc:
            return 400, {"error": f"{type(exc).__name__}"}
        if header.get("typ") != self.PUSH_TYPE or claims["page"]["version"] != 1 or claims["page"]["issuer"] != issuer:
            return 400, {"error": "not a v1 push from this issuer"}
        self.heartbeat_seconds = claims["heartbeat_seconds"]
        self.apply(claims["page"], now)
        return 200, {"cursor": self.cursor}

    # --- freshness of cached login (owner ruling 2, Dec 8, 2026) ---------------------------------------------------------------
    def contact(self, now=None, *, current=False):
        """Resume the clock on reachability. Reset freshness only when sync confirms the cache is current."""
        if now is None:
            return
        if current:
            self.last_synced_at = now
            self.outage_duration = timedelta()
        elif self.outage_since is not None:
            self.outage_duration += now - self.outage_since
        self.outage_since = None

    def unreachable(self, now):
        """An outage observed by sync or back-channel login pauses the freshness clock."""
        self.outage_since = self.outage_since or now

    def age(self, now) -> float:
        """Seconds of reachable-but-unsynced time since the last confirmation of freshness."""
        if self.last_synced_at is None:
            return float("inf")
        return ((self.outage_since or now) - self.last_synced_at - self.outage_duration).total_seconds()

    def claims(self, sub):
        u = self.users[sub]
        return {"sub": u["sub"], "email": u["email"], "name": u["name"], "grants": u["grants"], "tier": u["tier"], "rights": u["rights"]}

    def login(self, email, password, *, now=None):
        """Credential check against the cache alone (ruling 5a): the user, or None. Given `now`, it refuses when the cache has gone longer
        than the advertised limit without being confirmed current (reachable-but-unsynced time only; see age())."""
        from django.contrib.auth.hashers import check_password

        if now is not None and (self.max_age is None or self.age(now) > self.max_age):
            return None
        for u in self.users.values():
            if u["email"] == email.strip().lower() and u["is_active"] and u["password_hash"] and u["tier"] is not None:  # entitled = in the audience's reach (the tier), never a non-empty grants map
                return u if check_password(password, u["password_hash"]) else None
        return None
