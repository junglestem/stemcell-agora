"""docs/consumer-contract.md, executed: the shipped client declaration (deploy/oidc-clients.example.toml) brings up Moab and Canopy, and
the whole consumer story runs for each audience against the real issuer.
It also fails when the contract page's examples or role table drift from the live issuer and the catalog."""
import base64
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from apps.access import catalog
from apps.access import services as access
from apps.oidc import clients
from apps.oidc.models import ClientProfile
from config import testkit
from config.testkit import member


from . import support
from .support import bearer, with_issuer_key

ROOT = Path(settings.BASE_DIR)
EXAMPLE = (ROOT / "deploy" / "oidc-clients.example.toml").read_text()
CONTRACT = (ROOT / "docs" / "consumer-contract.md").read_text()
SHIPPED = EXAMPLE.replace("<stack>", "acme")
ROLES = {"canopy": ("canopy.manager", "canopy.viewer"), "moab": ("moab.viewer", "moab.operator")}


class DeclarationTests(SimpleTestCase):
    def test_the_example_declares_moab_and_canopy_each_as_login_plus_web(self):
        got = {d.id: (d.kind, d.audience, d.scopes) for d in clients.parse(SHIPPED)}
        web = ("openid", "profile", "email")
        self.assertEqual(got, {
            "canopy-login": ("login", "canopy", web), "canopy": ("web", "canopy", web),
            "moab-login": ("login", "moab", web), "moab": ("web", "moab", web),
        })

    def test_the_declared_callbacks_are_the_ones_the_contract_page_documents(self):
        for d in clients.parse(SHIPPED):
            for uri in d.redirect_uris:
                self.assertIn(uri.replace("acme", "<stack>"), CONTRACT, d.id)

    def test_the_example_holds_no_secret(self):
        self.assertNotRegex(EXAMPLE, r"(?i)secret\s*=")
        self.assertNotRegex(EXAMPLE, r"[A-Za-z0-9_\-]{40,}")


@with_issuer_key
class UnreplacedPlaceholderTests(TestCase):
    def test_an_unedited_copy_is_refused_so_a_placeholder_cannot_reach_production(self):
        with self.assertRaises(clients.ClientConfigError):
            clients.apply(clients.parse(EXAMPLE))
        self.assertFalse(ClientProfile.objects.exists())  # nothing half-applied


@with_issuer_key
class ConsumerStoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        self.secrets = {a.client_id: a.secret for a in clients.apply(clients.parse(SHIPPED))}
        self.ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "canopy.manager"), (w.north, "canopy.viewer"), (w.acme_root, "moab.viewer"), (w.south, "moab.operator"))

    def test_discovery_advertises_exactly_what_agora_does(self):
        doc = self.client.get("/.well-known/openid-configuration").json()
        self.assertEqual(doc["id_token_signing_alg_values_supported"], ["RS256"])  # no HS256: every client is RS256
        self.assertEqual(doc["response_types_supported"], ["code"])
        self.assertEqual(doc["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(set(doc["token_endpoint_auth_methods_supported"]), {"client_secret_post", "client_secret_basic"})
        self.assertTrue({"sub", "email", "name", "grants"} <= set(doc["claims_supported"]))
        self.assertTrue({"authorization_code", "refresh_token", "client_credentials", "password"} <= set(doc["grant_types_supported"]))
        self.assertTrue(doc["authorization_response_iss_parameter_supported"])
        self.assertNotIn("end_session_endpoint", doc)
        for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "jwks_uri"):
            self.assertTrue(doc[key].startswith(settings.AGORA_ISSUER + "/"), key)

    def test_back_channel_login_from_the_shipped_declaration_names_the_expected_identity(self):
        for audience in ("canopy", "moab"):
            with self.subTest(audience=audience):
                login = f"{audience}-login"
                ok = self.client.post("/token/", {"grant_type": "password", "username": "ann@acme.example", "password": testkit.PASSWORD, "scope": "openid profile email", "client_id": login, "client_secret": self.secrets[login]})
                self.assertEqual(ok.status_code, 200, ok.content)
                info = self.client.get("/userinfo/", **bearer(ok.json()["access_token"])).json()
                self.assertEqual(info["sub"], str(self.ann.pk))
                self.assertEqual(set(info["grants"]), set(ROLES[audience]))
                bad = self.client.post("/token/", {"grant_type": "password", "username": "ann@acme.example", "password": "wrong password entirely", "client_id": login, "client_secret": self.secrets[login]})
                self.assertEqual((bad.status_code, bad.json()["error"]), (400, "invalid_grant"))

    def test_the_whole_story_for_each_audience(self):
        for audience in ("canopy", "moab"):
            with self.subTest(audience=audience):
                self.client.logout()
                self._story(audience)

    def _story(self, audience):
        w, ann = self.w, self.ann
        # sign-in: code + PKCE, success redirect carries `iss`, token endpoint accepts HTTP basic client authentication
        support.sign_in(self.client, "ann@acme.example")
        verifier, challenge = support.pkce_pair()
        redirect = support.authorize(self.client, audience, challenge=challenge)
        self.assertEqual(parse_qs(urlparse(redirect["Location"]).query)["iss"], [settings.AGORA_ISSUER])
        basic = base64.b64encode(f"{audience}:{self.secrets[audience]}".encode()).decode()
        token = self.client.post("/token/", {"grant_type": "authorization_code", "code": support.code_from(redirect), "redirect_uri": support.REDIRECT[audience], "code_verifier": verifier}, HTTP_AUTHORIZATION=f"Basic {basic}")
        self.assertEqual(token.status_code, 200, token.content)
        token = token.json()

        claims = support.verified_claims(self.client, token["id_token"])
        self.assertEqual((claims["iss"], claims["aud"], claims["sub"]), (settings.AGORA_ISSUER, audience, str(ann.pk)))
        self.assertTrue(all(role.startswith(audience + ".") for role in claims["grants"]), claims["grants"])
        self.assertEqual(set(claims["grants"]), set(ROLES[audience]))
        info = self.client.get("/userinfo/", **bearer(token["access_token"])).json()
        self.assertEqual({k: info[k] for k in ("sub", "email", "name", "grants")}, {k: claims[k] for k in ("sub", "email", "name", "grants")})


        # a deactivation revokes an established session at refresh
        refreshed = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": audience, "client_secret": self.secrets[audience]})
        self.assertEqual(refreshed.status_code, 200)
        access.set_user_active(w.olive, ann, False)
        refused = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": refreshed.json()["refresh_token"], "client_id": audience, "client_secret": self.secrets[audience]})
        self.assertEqual((refused.status_code, refused.json()["error"]), (400, "invalid_grant"))
        access.set_user_active(w.olive, ann, True)

    def test_a_rotated_or_wrong_client_secret_is_invalid_client(self):
        for client_id in ("canopy", "moab"):
            response = self.client.post("/token/", {"grant_type": "authorization_code", "code": "x", "client_id": client_id, "client_secret": "not-the-secret"})
            self.assertEqual((response.status_code, response.json()["error"]), (401, "invalid_client"), client_id)


class ContractPageDriftTests(TestCase):
    """The page is checked against the code it describes, so a client PR checked against the page is checked against Agora."""

    def test_the_claims_example_has_exactly_the_claims_the_issuer_builds(self):
        from apps.oidc.claims import claims_for

        w = testkit.World()
        user = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "agora.tenant_admin"), (w.north, "canopy.viewer"))
        example = json.loads(re.search(r"```json\n(.*?)\n```", CONTRACT.split("## 4. Claims and roles", 1)[1], re.S).group(1).replace("…", ""))
        self.assertEqual(set(example), set(claims_for(user, "canopy")))

    def test_the_role_table_is_the_catalogs_set_for_each_client_audience(self):
        cat = catalog.load()
        for audience in ("canopy", "moab"):
            keys = {k for k, role in cat.roles.items() if role.module == audience}
            roles_section = CONTRACT.split("## 4. Claims and roles", 1)[1].split("## 5.", 1)[0]
            row = next(line for line in roles_section.splitlines() if line.startswith(f"| `{audience}` |"))
            self.assertEqual(set(re.findall(rf"`({audience}\.\w+)`", row)), keys, audience)
        self.assertEqual({k for k, r in cat.roles.items() if r.module == "canopy"}, {"canopy.admin", "canopy.manager", "canopy.viewer"})  # Canopy's own roles

    def test_every_documented_endpoint_is_mounted_and_the_unmounted_ones_are_not(self):
        for path in ("/.well-known/openid-configuration", "/.well-known/jwks.json", "/authorize/", "/token/", "/userinfo/", "/revoke_token/"):
            self.assertIn(path.split("?")[0], CONTRACT)
            self.assertNotEqual(self.client.get(path).status_code, 404, path)
        for path in ("/sync/v1/feed", "/sync/push/", "/introspect/", "/device/", "/register/", "/applications/"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
