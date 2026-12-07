"""Helpers that drive the issuer like a browser and a relying party would: sign in, authorize with PKCE, exchange the code, verify the
ID token's signature against the published JWKS."""
import base64
import hashlib
import json
import secrets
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

[[clients]]
id = "canopy-sync"
name = "Canopy identity cache"
kind = "sync"
audience = "canopy"
scopes = ["sync:read"]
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
    """The cache side of the ruling-5 contract (docs/sync-feed.md), in about thirty lines: apply pages, never write identity anywhere
    else, answer claims and password checks from what was synced. The feed tests drive it; the cutover work in Moab and Canopy builds
    the same behaviour over its own read-only tables."""

    def __init__(self):
        self.users, self.nodes, self.tenants = {}, {}, {}
        self.cursor, self.epoch = 0, None

    def apply(self, page: dict) -> bool:
        """Apply one page. Returns False when the page was DISCARDED because the issuer's feed identity changed (a different `epoch`, or a
        `head` behind our cursor, as after a restore from backup): everything cached is dropped and the next pull starts again at 0."""
        if self.epoch not in (None, page["epoch"]) or page["head"] < self.cursor:
            self.users, self.nodes, self.tenants, self.cursor, self.epoch = {}, {}, {}, 0, None
            return False
        self.epoch = page["epoch"]
        for row in page["tenants"]:
            self.tenants[row["id"]] = row
        for row in page["nodes"]:
            self.nodes[row["id"]] = row
        for row in page["users"]:
            self.users[row["sub"]] = row
        self.cursor = max(self.cursor, page["next_cursor"])
        return True

    def pull(self, client, token, limit=500):
        while True:
            response = client.get("/sync/v1/feed", {"after": self.cursor, "limit": limit}, **bearer(token))
            assert response.status_code == 200, response.content
            page = response.json()
            before = self.cursor
            if not self.apply(page):
                continue  # reset: pull again from zero
            if not page["has_more"] or self.cursor == before:
                return page

    def claims(self, sub):
        u = self.users[sub]
        return {"sub": u["sub"], "email": u["email"], "name": u["name"], "grants": u["grants"]}

    def login(self, email, password):
        """Credential check against the cache alone (ruling 5a): the user, or None."""
        from django.contrib.auth.hashers import check_password

        for u in self.users.values():
            if u["email"] == email.strip().lower() and u["is_active"] and u["password_hash"] and u["grants"]:
                return u if check_password(password, u["password_hash"]) else None
        return None
